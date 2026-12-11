/* ==========================================================
 * BlinkLab WS Client - 前端唯一 AI 入口
 * ==========================================================
 * 与后端严格对齐（schemas/api.py WSEvent + tools/ws_bridge.py + tools/schemas.py ToolResult）：
 *
 *   前端 → 后端 WSMessage:
 *     type                thread_id     payload
 *     ──────────────────────────────────────────────────────────────
 *     user_message        必需          { text, canvas_state, task_type }
 *     tool_result         必需          { correlation_id, tool_name, args,
 *                                         status(ok|error|partial), canvas_state?,
 *                                         output?, error?, structured? }
 *     heartbeat           必需          {}
 *
 *   后端 → 前端 WSMessage:
 *     type                payload
 *     ──────────────────────────────────────────────────────────────
 *     agent_thinking      { node }
 *     step_log            { step, detail, budget?, ... }   (逐步推送)
 *     need_tool           { tool_name, args, correlation_id, step_id }
 *     agent_done          { reply, canvas_state, step_log, token_usage, cost_estimated }
 *     agent_error         { message }
 *     heartbeat_ack       {}
 *     ack                 { received_type }
 *
 * 依赖（浏览器全局）：
 *   AppController.engine / connTool    画布引擎 & 连线工具
 *   window.globalUtils                  toast
 * ========================================================== */

class BlinkLabWSClient {
  constructor(options = {}) {
    this.wsUrl      = options.wsUrl || this._defaultUrl();
    this.app        = options.app || null;
    this.ws         = null;
    this.threadId   = null;
    this.connected  = false;
    this._handlers  = {};
  }

  _defaultUrl() {
    // 1) 显式覆盖（调试/特殊部署）
    const hardcoded = localStorage.getItem('blinklab_ws_url');
    if (hardcoded) return this._withKey(hardcoded);

    const proto = location.protocol === 'https:' ? 'wss' : 'ws';

    // 2) 同源优先：nginx 反代 / 后端 /static 时，WS 与页面同域，走 wss://域名/ws/agent
    //    仅本机开发端口（5173/8080/3000）回退到 8000
    const devPorts = ['5173', '8080', '3000'];
    const isLocal = ['localhost', '127.0.0.1'].includes(location.hostname);
    let host = location.host || 'localhost:8000';
    if (isLocal && devPorts.includes(location.port)) {
      host = location.hostname + ':8000';
    }
    return this._withKey(`${proto}://${host}/ws/agent`);
  }

  _withKey(url) {
    const params = [];
    const key = localStorage.getItem('blinklab_api_key');
    const token = localStorage.getItem('blinklab_session');
    if (key) params.push('api_key=' + encodeURIComponent(key));
    if (token) params.push('token=' + encodeURIComponent(token));
    if (!params.length) return url;
    const sep = url.includes('?') ? '&' : '?';
    return `${url}${sep}${params.join('&')}`;
  }

  on(event, fn) { this._handlers[event] = fn; }
  _emit(event, data) { if (this._handlers[event]) this._handlers[event](data); }

  // ===== 连接 =====
  connect(threadId) {
    if (this.ws && this.connected) return Promise.resolve(true);
    this.threadId = threadId || this._genThreadId();

    return new Promise((resolve, reject) => {
      try {
        this.ws = new WebSocket(this.wsUrl);
        this.ws.onopen = () => {
          this.connected = true;
          this._emit('connect', { thread_id: this.threadId });
          resolve(true);
        };
        this.ws.onmessage = (evt) => this._onMessage(evt);
        this.ws.onerror   = () => {
          this._emit('error', { message: 'WebSocket 连接失败' });
          reject(new Error('WebSocket 连接失败'));
        };
        this.ws.onclose = (evt) => {
          this.connected = false;
          const manual = this._manualClose;
          this._manualClose = false;
          if (evt.code === 4001) this._emit('auth-required', { code: 4001, reason: evt.reason });
          if (evt.code === 4003) this._emit('origin-denied', { code: 4003, reason: evt.reason });
          if (!manual) this._emit('disconnect', { code: evt.code, reason: evt.reason });
        };
      } catch (e) { reject(e); }
    });
  }

  disconnect() {
    this._manualClose = true;
    if (this.ws) { this.ws.close(); this.ws = null; }
    this.connected = false;
  }

  // 用户取消：后端没有专用取消消息，断开 WS 即可让 observe 节点收不到结果而结束本轮
  cancel() {
    if (this.ws) {
      this._manualClose = true;
      try { this.ws.close(4000, 'user cancelled'); } catch (e) {}
      this.ws = null;
    }
    this.connected = false;
    this._emit('cancelled', {});
  }
  isConnected() { return this.connected; }
  getThreadId() { return this.threadId; }
  _genThreadId() {
    return 'thread-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
  }

  // ===== 发送（严格 WSMessage schema）=====
  _send(type, payload = {}) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      console.warn('[BlinkLabWS] WS 未连接，丢弃:', type);
      return false;
    }
    const msg = { type, thread_id: this.threadId, payload };
    this.ws.send(JSON.stringify(msg));
    return true;
  }

  sendUserMessage(userText, taskType = 'code_wiring') {
    if (!this.connected) {
      globalUtils?.warning?.('后端未连接');
      return false;
    }
    return this._send('user_message', {
      text: userText,
      canvas_state: this._captureCanvasSnapshot(),
      task_type: taskType,
    });
  }

  sendHeartbeat() { return this._send('heartbeat'); }

  // ===== 接收（按 WSEvent 常量路由）=====
  _onMessage(evt) {
    let msg;
    try { msg = JSON.parse(evt.data); }
    catch (e) { console.error('[BlinkLabWS] 解析失败:', evt.data); return; }

    const type    = msg.type || '';
    const payload = msg.payload || {};

    switch (type) {
      case 'agent_thinking': this._emit('agent-thinking', payload); break;
      case 'step_log':       this._emit('step-log', payload);       break;
      case 'need_tool':      this._handleNeedTool(payload);         break;
      case 'batch_need_tool': this._handleBatchNeedTool(payload);  break;  // 批量优化
      case 'agent_done':     this._emit('agent-done', payload);     break;
      case 'agent_error':    this._emit('agent-error', payload);    break;
      case 'heartbeat_ack':  this._emit('heartbeat-ack', payload);  break;
      case 'ack':            /* no-op */                            break;
      default: console.log('[BlinkLabWS] 未知 type:', type, msg);
    }
  }

  // ===== need_tool：每次只推一条（后端逐条推送）=====
  async _handleNeedTool(payload) {
    const { tool_name, args, correlation_id, step_id } = payload;
    this._emit('need-tool', { tool_name, correlation_id, step_id });

    let result;
    try {
      this._emit('tool-call', { name: tool_name, args });
      result = await this._executeTool(tool_name, args);
    } catch (e) {
      console.error('[BlinkLabWS] 工具异常:', tool_name, e);
      result = { status: 'error', error: e.message || '执行异常' };
    }

    // 通知 UI：工具执行完成（用于在对话框中显示调用过程）
    this._emit('tool-result', {
      name: tool_name,
      status: result.status || 'ok',
      output: result.output,
      error: result.error,
      structured: result.structured,
    });

    // 回发 tool_result（严格 ToolResult schema + correlation_id 顶层）
    // 注：后端 handle_tool_result 从 payload 取 correlation_id
    this._send('tool_result', {
      correlation_id,
      tool_name,
      args,
      status:       result.status || 'ok',
      canvas_state: this._captureCanvasSnapshot(),
      output:       result.output,
      error:        result.error,
      structured:   result.structured,
    });
  }

  // ===== batch_need_tool：后端批量推送（1 次 round-trip 带 N 个工具）=====
  // 前端按顺序串行执行（保证 addComponent → wireComponents 依赖正确）
  // 每个 step 完成后回一条 TOOL_RESULT（各自 correlation_id）
  async _handleBatchNeedTool(payload) {
    const steps = payload.steps || [];
    const total = steps.length;
    console.log(`[BlinkLabWS] BATCH_NEED_TOOL: ${total} steps → 串行执行`);

    for (let i = 0; i < total; i++) {
      const step = steps[i];
      const { tool_name, args, correlation_id, step_id } = step;

      this._emit('need-tool', { tool_name, correlation_id, step_id, batch_index: i + 1, batch_total: total });
      this._emit('tool-call', { name: tool_name, args, batch_index: i + 1, batch_total: total });

      let result;
      try {
        result = await this._executeTool(tool_name, args);
      } catch (e) {
        console.error('[BlinkLabWS] 工具异常:', tool_name, e);
        result = { status: 'error', error: e.message || '执行异常' };
      }

      this._emit('tool-result', {
        name: tool_name,
        status: result.status || 'ok',
        output: result.output,
        error: result.error,
        structured: result.structured,
        batch_index: i + 1,
        batch_total: total,
      });

      this._send('tool_result', {
        correlation_id,
        tool_name,
        args,
        status:       result.status || 'ok',
        canvas_state: this._captureCanvasSnapshot(),
        output:       result.output,
        error:        result.error,
        structured:   result.structured,
      });

      console.log(`[BlinkLabWS] BATCH step ${i+1}/${total} done: ${tool_name} status=${result.status}`);
    }

    console.log(`[BlinkLabWS] BATCH_NEED_TOOL: ${total} steps all done ✅`);
  }

  // ===== 工具实现 =====
  async _executeTool(name, args) {
    const engine = this.app?.engine  || window.canvasEngine?.engine;
    const conn   = this.app?.connTool || window.connTool;
    const safeEngine = () => { if (!engine) throw new Error('CanvasEngine 未初始化'); return engine; };
    const safeConn   = () => { if (!conn)   throw new Error('ConnectionTool 未初始化'); return conn; };

    switch (name) {
      case 'addComponent': {
        // ---- 协议对齐修复 #1 ----
        // LLM (prompt) 给的 args: { componentType: "led", position?: {x,y} }
        // canvas-engine 要的:      { type, name, icon, width, height, pins, x, y }
        // 我们自动从 componentLib 查出完整定义（含 pins），组装成 engine 要的格式

        const appCtrl = this.app || window.appController || window.AppController;
        const compLib = appCtrl?.componentLib || [];

        // 同时兼容 LLM 的 componentType 和前端 drag-drop 的 type
        const compType = args.componentType || args.type;
        if (!compType) {
          return { status: 'error', error: 'addComponent 缺少 componentType 参数' };
        }

        // 1. 先查 componentLib（有完整 pins）
        let def = compLib.find(c => c.type === compType);
        // 也查 alias（LLM 可能说"限流电阻"→resistor）
        if (!def) {
          def = compLib.find(c => (c.alias || []).includes(compType));
        }
        // 2. 如果没找到（比如 Arduino Uno 开发板），尝试走 _switchBoard
        if (!def && (compType === 'arduino_uno' || compType === 'arduino_nano' || compType === 'esp32')) {
          const result = this._tryAddBoard(compType);
          if (result) return result;
        }
        // 3. 实在找不到，构造一个最小可用的（空 pins = 没引脚，LLM 无法连线）
        if (!def) {
          console.warn('[BlinkLabWS] componentType=' + compType + ' 不在库中，构造空 pins 占位');
          def = { type: compType, name: compType, icon: '🔧', width: 80, height: 55, pins: [] };
        }

        // 解析 LLM 给的 position
        const pos = args.position || {};
        const x = pos.x ?? args.x ?? 100 + Math.random() * 200;
        const y = pos.y ?? args.y ?? 100 + Math.random() * 200;

        const comp = {
          type:   def.type,
          name:   def.name || def.type,
          icon:   def.icon || '🔧',
          width:  def.width || 80,
          height: def.height || 55,
          pins:   def.pins ? def.pins.map(p => ({ ...p })) : [],   // 深拷贝 pins！
          params: def.params || {},
          svgContent: def.svgContent || '',   // PCB 皮肤：真实器件渲染
          x, y,
        };
        const r = safeEngine().addComponent(comp);
        return {
          status: 'ok',
          structured: {
            component_id: r.id,
            name: r.name,
            pins_count: (r.pins || []).length,
            type: r.type,
          }
        };
      }

      case 'removeComponent': {
        const e = safeEngine();
        const c = safeConn();
        const id = args.component_id || args.id;
        const obj = e.findObj(id);
        if (!obj) return { status: 'error', error: `元件不存在: ${id}` };
        c.removeWiresForObject?.(obj.id);
        e.deleteObject(obj);
        return { status: 'ok', structured: { removed_id: obj.id } };
      }

      case 'wireComponents': {
        // ---- 协议对齐修复 #2 ----
        // LLM (prompt) 给的 args.wires: [{ from_pin: "led.anode", to_pin: "resistor.pin2" }]
        // connection-tool.addAIWires 支持点分字符串但不做 pin 校验和 alias 映射
        // 我们先 _resolvePinRef（完整校验+alias），再把规范化结果传给 addAIWires 渲染

        const c = safeConn();
        const e = safeEngine();
        const wires = args.wires || [];
        const ok = [], failed = [];
        const normalizedSpecs = [];

        for (const w of wires) {
          const fromObj = this._resolvePinRef(w.from_pin || w.fromPin, e);
          const toObj   = this._resolvePinRef(w.to_pin   || w.toPin,   e);
          if (!fromObj || !toObj) {
            failed.push({
              error: 'from_pin 解析失败: ' + (w.from_pin || w.fromPin) +
                     (!fromObj ? '' : ' | to_pin 解析失败: ' + (w.to_pin || w.toPin)),
              from: w.from_pin || w.fromPin,
              to:   w.to_pin   || w.toPin,
            });
            continue;
          }
          normalizedSpecs.push({
            from: { objId: fromObj.objId, pinId: fromObj.pinId },
            to:   { objId: toObj.objId,   pinId: toObj.pinId },
            type: w.type || 'ai',
          });
          ok.push({ from: w.from_pin || w.fromPin, to: w.to_pin || w.toPin });
        }

        // 渲染到画布
        if (normalizedSpecs.length && typeof c.addAIWires === 'function') {
          c.addAIWires(normalizedSpecs);
        }

        return {
          status: failed.length ? 'partial' : 'ok',
          structured: { wired: ok, failed, total: wires.length }
        };
      }

      case 'removeWire': {
        const c = safeConn();
        c.removeWire?.(args.wire_id || args.id);
        return { status: 'ok', structured: { removed_wire_id: args.wire_id || args.id } };
      }

      case 'validateWiring': {
        const c = safeConn();
        const e = safeEngine();
        const judge = window.constraintJudge || window.constraint_judge;
        const violations = judge?.checkAll?.(e, c.wires || []) || [];
        return {
          status: violations.length ? 'error' : 'ok',
          structured: { violations, wires_count: (c.wires || []).length }
        };
      }

      case 'fixWiring': {
        // 同时支持三种格式：
        // ① prompt 新格式: { actions: [{ action: "remove", target: "w_xxx" }, ...] }
        // ② 旧简写: { remove_wire_ids: [...], add_wires: [...] }
        // ③ 混合: 都有就都处理
        const actions = args.actions || [];
        const removeIds = [];
        const addWires = [];

        // ① 新格式
        for (const a of actions) {
          if (!a || typeof a !== 'object') continue;
          if (a.action === 'remove' && a.target) removeIds.push(a.target);
          if (a.action === 'rewire' && a.target) removeIds.push(a.target);
          if (a.action === 'add_component') {
            try { await this._executeTool('addComponent', a.params || {}); } catch {}
          }
        }

        // ② 旧格式兼容
        const legacyRemove = args.remove_wire_ids || args.removeWireIds || [];
        const legacyAdd = args.add_wires || args.addWires || [];
        removeIds.push(...legacyRemove);
        addWires.push(...legacyAdd);

        // 去重
        const uniqueRemove = [...new Set(removeIds)];
        const results = { removed: [], added: [] };

        for (const id of uniqueRemove) {
          try {
            const r = await this._executeTool('removeWire', { wire_id: id });
            results.removed.push(r);
          } catch {}
        }
        if (addWires.length) {
          try {
            const r = await this._executeTool('wireComponents', { wires: addWires });
            results.added.push(r);
          } catch {}
        }
        return { status: 'ok', structured: { applied: true, ...results } };
      }

      case 'generateCode': {
        const code = args.code || args.content || '';
        if (!code.trim()) {
          return { status: 'error', error: 'generateCode 缺少 code 字段（LLM 未返回代码内容）' };
        }
        this._emit('code-generated', { code });
        return { status: 'ok', output: code, structured: { length: code.length } };
      }

      case 'getCanvasState': {
        // 查询工具：返回当前画布完整快照给 LLM
        const e = this.app?.engine || window.canvasEngine?.engine;
        const c = this.app?.connTool || window.connTool;
        const components = (e?.components || []).map(cp => ({
          id: cp.id, type: cp.type, name: cp.name,
          pins: (cp.pins || []).map(p => ({ id: p.id, name: p.name, type: p.type })),
        }));
        const wires = (c?.wires || []).map(w => ({
          id: w.id,
          from_pin: (w.from?.objId ? `${w.from.objId}.${w.from.pinId}` : w.from_pin) || null,
          to_pin: (w.to?.objId ? `${w.to.objId}.${w.to.pinId}` : w.to_pin) || null,
        }));
        const board = (e?.boards || [])[0] || null;
        return {
          status: 'ok',
          structured: { components, wires, board },
          canvas_state: { components, wires, board },
        };
      }

      default:
        return { status: 'error', error: `未知工具: ${name}` };
    }
  }

  // ===== 辅助：解析 pin 引用字符串 =====
  // 支持格式:
  //   "led_1.anode"  → { objId: "led_1", pinId: "anode" }
  //   "r1.pin1"      → { objId: "r1", pinId: "pin1" }
  //   "arduino_uno.gnd" → 自动匹配 gnd1 / gnd2
  _resolvePinRef(ref, engine) {
    if (!ref || typeof ref !== 'string') return null;
    const parts = ref.split('.');
    if (parts.length !== 2) return null;
    const [objIdOrAlias, pinId] = parts;

    // 先试 objId 精确匹配
    let obj = (engine.components || []).find(c => c.id === objIdOrAlias);
    // 再试 type 匹配（LLM 可能说 "led.anode" 指第一个 led 实例）
    if (!obj) {
      obj = (engine.components || []).find(c => c.type === objIdOrAlias);
    }
    // 也在 boards 里找
    if (!obj) {
      obj = (engine.boards || []).find(b => b.id === objIdOrAlias);
    }
    if (!obj) {
      // boards 里按 type 找
      obj = (engine.boards || []).find(b => b.type === objIdOrAlias);
    }
    if (!obj) return null;

    const pins = obj.pins || [];

    // 1. 精确匹配
    let pin = pins.find(p => p.id === pinId);
    // 2. name 匹配（比如 pinId="D9" 但实际 id="d9"）
    if (!pin) pin = pins.find(p => p.name?.toLowerCase() === pinId.toLowerCase());
    // 3. 别名映射（开发板电源 + 元件引脚别名）
    if (!pin) {
      // 先按元件 type 推断 pin 别名（比如 button.pin1 → button.vcc）
      const typeAliases = this._getPinAliasMap(obj?.type);
      if (typeAliases[pinId]) {
        pin = pins.find(p => p.id === typeAliases[pinId]);
      }
    }
    if (!pin) {
      const aliasMap = {
        // GND 统一别名：选第一个
        'gnd':   () => pins.find(p => p.id.startsWith('gnd')) || pins.find(p => p.type === 'ground'),
        'ground':() => pins.find(p => p.id.startsWith('gnd')) || pins.find(p => p.type === 'ground'),
        // 5V
        '5v':    () => pins.find(p => p.id === '5v' || p.name === '5V'),
        '3v3':   () => pins.find(p => p.id === '33v' || p.name === '3.3V' || p.name === '3V3'),
        'vin':   () => pins.find(p => p.id === 'vin'),
      };
      if (aliasMap[pinId]) pin = aliasMap[pinId]();
    }
    // 4. 大小写不敏感匹配（最后兜底）
    if (!pin) pin = pins.find(p => p.id.toLowerCase() === pinId.toLowerCase());

    if (!pin) {
      console.warn('[BlinkLabWS] pin 不存在: ' + ref + '，元件 ' + obj.id + '(' + obj.type + ') 的 pins: ' +
        pins.map(p => p.id + (p.name && p.name !== p.id ? '/' + p.name : '')).join(','));
      return null;
    }
    return { objId: obj.id, pinId: pin.id };   // 返回规范化后的真实 pin.id
  }

  // ===== 辅助：元件引脚别名表 =====
  // LLM 可能偶发用错 pin 名，这里做容错映射
  _getPinAliasMap(compType) {
    const table = {
      button:   { pin1: 'vcc', pin2: 'signal', pin3: 'gnd', common: 'signal', no: 'vcc', nc: 'gnd' },
      switch:   { pin1: 'vcc', pin2: 'signal', pin3: 'gnd', common: 'signal', no: 'vcc', nc: 'gnd' },
      buzzer:   { positive: 'vcc', negative: 'gnd', signal: 'sig', sig: 'sig' },
      led:      { positive: 'anode', negative: 'cathode', plus: 'anode', minus: 'cathode' },
      dht11:    { sda: 'data', dat: 'data', dout: 'data' },
      ds18b20:  { sda: 'data', dat: 'data', dout: 'data' },
      relay:    { signal: 'in', sig: 'in' },
      servo:    { signal: 'sig', in: 'sig' },
      potentiometer: { plus: 'pin1', vcc: 'pin1', gnd: 'pin3', minus: 'pin3' },
      diode:    { plus: 'anode', negative: 'cathode', minus: 'cathode' },
      transistor:{ c: 'collector', e: 'emitter', b: 'base' },
    };
    return table[compType] || {};
  }

  // ===== 辅助：尝试加开发板 =====
  _tryAddBoard(boardType) {
    const appCtrl = this.app || window.appController || window.AppController;
    if (appCtrl && typeof appCtrl._switchBoard === 'function') {
      try {
        appCtrl._switchBoard(boardType);
        // _switchBoard 里会自动把开发板加到 canvas
        return {
          status: 'ok',
          structured: { component_id: boardType, name: boardType + ' (board)', pins_count: 0 }
        };
      } catch (e) {
        return { status: 'error', error: '_switchBoard 失败: ' + e.message };
      }
    }
    return null;
  }

  // ===== 画布快照（对齐后端 CanvasState schema）=====
  _captureCanvasSnapshot() {
    const e = this.app?.engine  || window.canvasEngine?.engine;
    const c = this.app?.connTool || window.connTool;
    if (!e) return { components: [], wires: [], boards: [], selected_component_ids: [] };

    return {
      components: (e.components || []).map(c => ({
        id: c.id, type: c.type, name: c.name,
        x: c.x, y: c.y, width: c.width, height: c.height,
        pins:  (c.pins || []).map(p => ({ id: p.id, name: p.name, type: p.type })),
        params: c.params || {},
      })),
      boards: (e.boards || []).map(b => ({
        id: b.id, type: b.type, name: b.name,
        x: b.x, y: b.y, width: b.width, height: b.height,
        pins: (b.pins || []).map(p => ({ id: p.id, name: p.name, type: p.type })),
      })),
      wires: (c?.wires || []).map(w => ({
        id: w.id, type: w.type || 'ai',
        from: { objId: w.from?.objId, pinId: w.from?.pinId },
        to:   { objId: w.to?.objId,   pinId: w.to?.pinId },
      })),
      selected_component_ids: [],
    };
  }
}

window.BlinkLabWSClient = BlinkLabWSClient;
