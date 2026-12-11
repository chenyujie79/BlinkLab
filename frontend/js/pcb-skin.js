/**
 * pcb-skin.js — BlinkLab PCB 裸板视觉皮肤
 * 设计语言：阻焊层 / 丝印 / 铜箔 / 镀金焊盘
 * 元件与开发板以真实器件形态渲染，形状本身即解释，无需名称标签。
 */
(function () {
  'use strict';

  /* ============ 调色板（CSS 变量注入） ============ */
  const THEME = `
  :root {
    /* 阻焊层 */
    --pcb-mask:        #0e2f21;
    --pcb-mask-2:      #123a29;
    --pcb-mask-dark:   #0a2419;
    /* 丝印 */
    --pcb-silk:        #e8e6d9;
    --pcb-silk-dim:    rgba(232,230,217,.45);
    /* 铜箔 */
    --pcb-copper:      #d9a441;
    --pcb-copper-dim:  rgba(217,164,65,.35);
    /* 焊盘 */
    --pcb-pad:         #c9a227;
    --pcb-pad-ring:    #8a6d1c;
    /* 板卡阻焊色 */
    --board-arduino:   #00818a;
    --board-esp32:     #1b1e28;
    --board-stc:       #22406b;
    /* 面板 */
    --panel-bg:        #101613;
    --panel-edge:      #233028;
    --panel-ink:       #cfd6cd;
    /* 状态 */
    --sig-power:       #e0564b;
    --sig-ground:      #2b2f2b;
    --sig-digital:     #d9a441;
    --sig-analog:      #4f9e8f;
    --sig-active:      #ffd970;
    /* 字体 */
    --font-mono: "JetBrains Mono","IBM Plex Mono",ui-monospace,"Cascadia Mono",Consolas,monospace;
  }

  html, body {
    background: var(--pcb-mask-dark);
    color: var(--panel-ink);
    font-family: var(--font-mono);
  }
  `;

  /* ============ 通用 SVG 小件 ============ */
  const P = {
    // 镀金焊盘（圆盘 + 内孔）
    pad(cx, cy, r = 5, cls = '') {
      return `<circle cx="${cx}" cy="${cy}" r="${r}" fill="url(#padGold)" stroke="#6e5513" stroke-width="0.8" class="pcb-pad ${cls}"/>
              <circle cx="${cx}" cy="${cy}" r="${r * 0.38}" fill="#0e2f21" stroke="#6e5513" stroke-width="0.6"/>`;
    },
    // 丝印文字
    silk(x, y, str, size = 7, anchor = 'middle', rotate = null) {
      const tr = rotate ? ` transform="rotate(${rotate} ${x} ${y})"` : '';
      return `<text x="${x}" y="${y}" font-family="var(--font-mono)" font-size="${size}" fill="rgba(232,230,217,.85)" text-anchor="${anchor}" letter-spacing="0.5"${tr} style="pointer-events:none;user-select:none">${str}</text>`;
    },
    // 渐变定义（每个 SVG 内自带）
    defs(id) {
      return `<defs>
        <radialGradient id="padGold" cx="35%" cy="35%" r="80%">
          <stop offset="0%" stop-color="#f0d060"/><stop offset="55%" stop-color="#c9a227"/><stop offset="100%" stop-color="#8a6d1c"/>
        </radialGradient>
        <radialGradient id="ledGlowR" cx="50%" cy="40%" r="65%">
          <stop offset="0%" stop-color="#ff8a7a"/><stop offset="45%" stop-color="#e0311e"/><stop offset="100%" stop-color="#7d1005"/>
        </radialGradient>
        <linearGradient id="metalPin" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stop-color="#9aa3a8"/><stop offset="45%" stop-color="#e8edef"/><stop offset="100%" stop-color="#7d868c"/>
        </linearGradient>
        <linearGradient id="resBody" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#d9b98c"/><stop offset="50%" stop-color="#c8a06a"/><stop offset="100%" stop-color="#9c7a4b"/>
        </linearGradient>
        <linearGradient id="capBody" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stop-color="#2c3550"/><stop offset="50%" stop-color="#44507a"/><stop offset="100%" stop-color="#232a40"/>
        </linearGradient>
        <linearGradient id="servoBody" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#26527e"/><stop offset="55%" stop-color="#1c3f63"/><stop offset="100%" stop-color="#14304c"/>
        </linearGradient>
        <linearGradient id="relayBody" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#1c3f8f"/><stop offset="55%" stop-color="#153370"/><stop offset="100%" stop-color="#102757"/>
        </linearGradient>
        <linearGradient id="chipBody" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#3a3f45"/><stop offset="50%" stop-color="#26292e"/><stop offset="100%" stop-color="#1b1d21"/>
        </linearGradient>
        <linearGradient id="usbMetal" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#c3ccd2"/><stop offset="50%" stop-color="#93a0a8"/><stop offset="100%" stop-color="#6b767d"/>
        </linearGradient>
      </defs>`;
    },
  };

  /* ============================================================
   * 元件 SVG 工厂 — 每种元件返回 { w, h, svg, pinAnchors? }
   * 坐标系：左上角 (0,0)，大小与 componentLib 中 width/height 对齐
   * ============================================================ */
  const Components = {

    /* ---- LED 5mm 圆顶（anode 长腿在左，cathode 平边在右） ---- */
    led(w = 48, h = 64) {
      const cx = w / 2;
      return `${P.defs()}
        <!-- 通电光晕层（默认熄灭，.sim-led-on 激活） -->
        <ellipse class="pcb-led-glow" cx="${cx}" cy="18" rx="24" ry="26" fill="url(#ledGlowR)" opacity="0"/>
        <ellipse class="pcb-led-halo" cx="${cx}" cy="18" rx="34" ry="36" fill="#ff5030" opacity="0"/>
        <!-- 引脚 -->
        <rect x="${cx - 7}" y="${h - 26}" width="2.6" height="26" fill="url(#metalPin)"/>
        <rect x="${cx + 4.4}" y="${h - 22}" width="2.6" height="22" fill="url(#metalPin)"/>
        <!-- 胶体 -->
        <path class="pcb-led-body" d="M ${cx - 13} ${h - 30}
                 L ${cx - 13} 22
                 Q ${cx - 13} 4 ${cx} 4
                 Q ${cx + 13} 4 ${cx + 13} 22
                 L ${cx + 13} ${h - 30} Z"
              fill="url(#ledGlowR)" fill-opacity="0.92" stroke="#5e0d04" stroke-width="1"/>
        <!-- 底座裙边（cathode 侧平边） -->
        <path d="M ${cx - 15} ${h - 30} h30 v5 h-30 Z" fill="#a11708"/>
        <rect x="${cx + 8}" y="${h - 31}" width="7" height="6" fill="#7d1005"/>
        <!-- 内部晶杯反光 -->
        <ellipse cx="${cx - 3}" cy="16" rx="4" ry="7" fill="#ffb3a6" opacity="0.55"/>`;
    },

    /* ---- 电阻 轴向色环（1/4W 直插） ---- */
    resistor(w = 76, h = 26) {
      const cy = h / 2, bw = 34, bh = 13;
      const x0 = (w - bw) / 2;
      return `${P.defs()}
        <!-- 两端引脚 -->
        <rect x="0" y="${cy - 1.3}" width="${x0 + 2}" height="2.6" fill="url(#metalPin)"/>
        <rect x="${w - x0 - 2}" y="${cy - 1.3}" width="${x0 + 2}" height="2.6" fill="url(#metalPin)"/>
        <!-- 本体 -->
        <rect x="${x0}" y="${cy - bh / 2}" width="${bw}" height="${bh}" rx="6" fill="url(#resBody)" stroke="#7a5f38" stroke-width="0.7"/>
        <!-- 色环 棕-黑-红-金 = 1k -->
        <rect x="${x0 + 6}"  y="${cy - bh / 2}" width="3.2" height="${bh}" fill="#5a2d12"/>
        <rect x="${x0 + 12}" y="${cy - bh / 2}" width="3.2" height="${bh}" fill="#141414"/>
        <rect x="${x0 + 18}" y="${cy - bh / 2}" width="3.2" height="${bh}" fill="#b3221a"/>
        <rect x="${x0 + bw - 9}" y="${cy - bh / 2}" width="3.4" height="${bh}" fill="#c9a227"/>`;
    },

    /* ---- 电解电容（负极条纹侧 = neg） ---- */
    capacitor(w = 40, h = 52) {
      const cx = w / 2;
      return `${P.defs()}
        <rect x="${cx - 6}" y="${h - 14}" width="2.4" height="14" fill="url(#metalPin)"/>
        <rect x="${cx + 3.6}" y="${h - 14}" width="2.4" height="14" fill="url(#metalPin)"/>
        <rect x="${cx - 11}" y="6" width="22" height="${h - 20}" rx="3" fill="url(#capBody)" stroke="#171c2c" stroke-width="0.8"/>
        <!-- 防爆纹 -->
        <path d="M ${cx - 4} 6 l3 3 m0 -3 l-3 3 M ${cx + 2} 6 l3 3 m0 -3 l-3 3" stroke="#6b76a0" stroke-width="0.9"/>
        <!-- 负极条纹 -->
        <rect x="${cx - 11}" y="10" width="4.6" height="${h - 28}" fill="#c7cede" opacity="0.9"/>
        <text x="${cx - 8.7}" y="${h / 2}" font-size="9" fill="#2c3550" text-anchor="middle" font-weight="bold" style="pointer-events:none">−</text>`;
    },

    /* ---- 轻触按钮 6x6mm ---- */
    button(w = 46, h = 46) {
      const cx = w / 2, cy = h / 2;
      return `${P.defs()}
        <!-- 四脚 -->
        <rect x="4"  y="${cy - 10}" width="8" height="3" fill="url(#metalPin)"/>
        <rect x="4"  y="${cy + 7}"  width="8" height="3" fill="url(#metalPin)"/>
        <rect x="${w - 12}" y="${cy - 10}" width="8" height="3" fill="url(#metalPin)"/>
        <rect x="${w - 12}" y="${cy + 7}"  width="8" height="3" fill="url(#metalPin)"/>
        <!-- 底座 -->
        <rect x="${cx - 15}" y="${cy - 15}" width="30" height="30" rx="3" fill="#20242a" stroke="#0c0e11" stroke-width="1"/>
        <!-- 按钮帽（.sim-pressed 下沉） -->
        <g class="pcb-btn-cap">
          <circle cx="${cx}" cy="${cy}" r="8.5" fill="#3c434c" stroke="#171a1f" stroke-width="1"/>
          <circle cx="${cx}" cy="${cy}" r="5" fill="#59636e"/>
          <ellipse cx="${cx - 2}" cy="${cy - 2.4}" rx="2.6" ry="1.7" fill="#8b97a3" opacity="0.8"/>
        </g>`;
    },

    /* ---- 拨动开关 ---- */
    switch(w = 52, h = 30) {
      const cy = h / 2;
      return `${P.defs()}
        <rect x="2" y="${cy - 2}" width="10" height="4" fill="url(#metalPin)"/>
        <rect x="${w - 12}" y="${cy - 2}" width="10" height="4" fill="url(#metalPin)"/>
        <rect x="12" y="${cy - 9}" width="${w - 24}" height="18" rx="3" fill="#2a2f36" stroke="#14171b" stroke-width="1"/>
        <rect x="15" y="${cy - 6}" width="${w - 34}" height="12" rx="2" fill="#3d444d"/>
        <circle class="pcb-sw-knob" cx="${w - 21}" cy="${cy}" r="4.6" fill="#b9c2ca" stroke="#6c757d" stroke-width="0.8"/>`;
    },

    /* ---- 有源蜂鸣器 ---- */
    buzzer(w = 46, h = 46) {
      const cx = w / 2, cy = h / 2;
      return `${P.defs()}
        <rect x="${cx - 9}" y="${h - 8}" width="2.4" height="8" fill="url(#metalPin)"/>
        <rect x="${cx + 6.6}" y="${h - 8}" width="2.4" height="8" fill="url(#metalPin)"/>
        <!-- 声波扩散圈（.sim-buzzer-active 激活） -->
        <circle class="pcb-buzz-wave w1" cx="${cx}" cy="${cy}" r="19" fill="none" stroke="#ffd970" stroke-width="1.6" opacity="0"/>
        <circle class="pcb-buzz-wave w2" cx="${cx}" cy="${cy}" r="19" fill="none" stroke="#ffd970" stroke-width="1.2" opacity="0"/>
        <g class="pcb-buzz-body">
          <circle cx="${cx}" cy="${cy}" r="19" fill="#1b1e24" stroke="#0c0e11" stroke-width="1.2"/>
          <circle cx="${cx}" cy="${cy}" r="15.5" fill="#262b33"/>
          <circle class="pcb-buzz-core" cx="${cx}" cy="${cy}" r="3.4" fill="#0c0e11"/>
          <text x="${cx}" y="${cy - 19 + 6}" font-size="8" fill="#c8ccd2" text-anchor="middle" style="pointer-events:none">+</text>
        </g>`;
    },

    /* ---- 直流电机 ---- */
    motor(w = 58, h = 46) {
      const cx = w / 2, cy = h / 2;
      const axleX = 12 + 17 + 8;
      return `${P.defs()}
        <rect x="2" y="${cy - 8}" width="10" height="4" fill="url(#metalPin)"/>
        <rect x="2" y="${cy + 4}" width="10" height="4" fill="url(#metalPin)"/>
        <rect x="12" y="${cy - 14}" width="34" height="28" rx="4" fill="url(#metalPin)" stroke="#5d666c" stroke-width="0.8"/>
        <rect x="12" y="${cy - 14}" width="6" height="28" rx="3" fill="#3f474d"/>
        <!-- 转子（.sim-motor-running 激活旋转） -->
        <g class="pcb-motor-rotor">
          <circle cx="${axleX}" cy="${cy}" r="4.6" fill="#2a2f34" stroke="#15181b" stroke-width="0.8"/>
          <line x1="${axleX}" y1="${cy - 4.4}" x2="${axleX}" y2="${cy + 4.4}" stroke="#c9a227" stroke-width="1.4"/>
          <line x1="${axleX - 4.4}" y1="${cy}" x2="${axleX + 4.4}" y2="${cy}" stroke="#c9a227" stroke-width="1.4"/>
        </g>
        <rect x="46" y="${cy - 1.6}" width="10" height="3.2" fill="url(#metalPin)"/>
        <text x="29" y="${cy + 3.5}" font-size="9" fill="#1e2429" text-anchor="middle" font-weight="bold" style="pointer-events:none">M</text>`;
    },

    /* ---- 舵机 SG90 ---- */
    servo(w = 56, h = 58) {
      return `${P.defs()}
        <!-- 线束 -->
        <path d="M ${w - 4} ${h - 12} q10 2 12 10" stroke="#8a2b20" stroke-width="2.4" fill="none"/>
        <path d="M ${w - 4} ${h - 8}  q10 2 12 10" stroke="#6b4a12" stroke-width="2.4" fill="none"/>
        <path d="M ${w - 4} ${h - 4}  q10 2 12 10" stroke="#222" stroke-width="2.4" fill="none"/>
        <!-- 外壳 -->
        <rect x="4" y="14" width="${w - 14}" height="${h - 22}" rx="4" fill="url(#servoBody)" stroke="#0f2438" stroke-width="1"/>
        <rect x="2" y="22" width="${w - 10}" height="5" rx="2" fill="#2e608f"/>
        <!-- 输出轴 + 摇臂（.sim-servo-active 激活摆动） -->
        <circle cx="${w / 2 - 3}" cy="14" r="6.4" fill="#dfe5ea" stroke="#9aa4ab" stroke-width="0.8"/>
        <g class="pcb-servo-arm">
          <rect x="${w / 2 - 12}" y="12.4" width="18" height="3.2" rx="1.6" fill="#e8edf1" stroke="#9aa4ab" stroke-width="0.6"/>
        </g>`;
    },

    /* ---- 电位器 ---- */
    potentiometer(w = 48, h = 48) {
      const cx = w / 2, cy = h / 2 - 3;
      return `${P.defs()}
        <rect x="${cx - 12}" y="${h - 9}" width="2.6" height="9" fill="url(#metalPin)"/>
        <rect x="${cx - 1.3}" y="${h - 9}" width="2.6" height="9" fill="url(#metalPin)"/>
        <rect x="${cx + 9.4}" y="${h - 9}" width="2.6" height="9" fill="url(#metalPin)"/>
        <circle cx="${cx}" cy="${cy}" r="16" fill="url(#metalPin)" stroke="#5d666c" stroke-width="0.8"/>
        <circle cx="${cx}" cy="${cy}" r="11.5" fill="#20242a"/>
        <line x1="${cx}" y1="${cy}" x2="${cx + 7.5}" y2="${cy - 7.5}" stroke="#e8e6d9" stroke-width="2.4" stroke-linecap="round"/>`;
    },

    /* ---- DHT11 温湿度 ---- */
    dht11(w = 44, h = 54) {
      return `${P.defs()}
        <rect x="6" y="${h - 10}" width="2.4" height="10" fill="url(#metalPin)"/>
        <rect x="${w / 2 - 1.2}" y="${h - 10}" width="2.4" height="10" fill="url(#metalPin)"/>
        <rect x="${w - 8.4}" y="${h - 10}" width="2.4" height="10" fill="url(#metalPin)"/>
        <rect x="3" y="3" width="${w - 6}" height="${h - 13}" rx="3" fill="#2a6db0" stroke="#174b80" stroke-width="1"/>
        ${Array.from({ length: 4 }, (_, r) => Array.from({ length: 6 }, (_, c) =>
          `<rect x="${7 + c * 5.4}" y="${7 + r * 8.4}" width="3.4" height="5.4" rx="1" fill="#0f2f52"/>`
        ).join('')).join('')}`;
    },

    /* ---- DS18B20 (TO-92 三脚黑胶) ---- */
    ds18b20(w = 34, h = 44) {
      const cx = w / 2;
      return `${P.defs()}
        <rect x="${cx - 7}" y="${h - 16}" width="2.2" height="16" fill="url(#metalPin)"/>
        <rect x="${cx - 1.1}" y="${h - 16}" width="2.2" height="16" fill="url(#metalPin)"/>
        <rect x="${cx + 4.8}" y="${h - 16}" width="2.2" height="16" fill="url(#metalPin)"/>
        <path d="M ${cx - 11} ${h - 14} L ${cx - 11} 12 A 11 11 0 0 1 ${cx + 11} 12 L ${cx + 11} ${h - 14} Z"
              fill="url(#chipBody)" stroke="#101214" stroke-width="1"/>
        ${P.silk(cx, 20, '18B20', 6.5)}`;
    },

    /* ---- HC-SR04 超声波 ---- */
    hcsr04(w = 90, h = 44) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="3" fill="#123a6b" stroke="#0b2547" stroke-width="1"/>
        ${[26, w - 26].map((cx, i) => `
          <circle class="pcb-sonar-ping" cx="${cx}" cy="${h / 2}" r="15" fill="none" stroke="#7fd4ff" stroke-width="1.4" opacity="0"/>
          <circle cx="${cx}" cy="${h / 2}" r="15" fill="#aeb9c4" stroke="#5d6a77" stroke-width="1"/>
          <circle cx="${cx}" cy="${h / 2}" r="11" fill="#8896a3"/>
          <circle cx="${cx}" cy="${h / 2}" r="7.5" fill="#a7b4c0"/>
          <circle cx="${cx}" cy="${h / 2}" r="3.5" fill="#7b8a97"/>`).join('')}
        ${P.silk(w / 2, 10, 'HC-SR04', 7)}
        <rect x="${w / 2 - 8}" y="${h - 9}" width="2.2" height="9" fill="url(#metalPin)"/>
        <rect x="${w / 2 - 2}" y="${h - 9}" width="2.2" height="9" fill="url(#metalPin)"/>
        <rect x="${w / 2 + 4}" y="${h - 9}" width="2.2" height="9" fill="url(#metalPin)"/>
        <rect x="${w / 2 + 10}" y="${h - 9}" width="2.2" height="9" fill="url(#metalPin)"/>`;
    },

    /* ---- OLED SSD1306 ---- */
    oled_ssd1306(w = 66, h = 48) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="2" fill="#101418" stroke="#06080a" stroke-width="1"/>
        <rect x="6" y="8" width="${w - 12}" height="${h - 20}" fill="#06121f" stroke="#0e2438" stroke-width="0.8"/>
        <text x="${w / 2}" y="${h / 2 + 1}" font-size="7" fill="#3f7fd9" text-anchor="middle" font-family="var(--font-mono)" style="pointer-events:none">HELLO_</text>
        <rect x="10" y="${h - 7}" width="2.2" height="7" fill="url(#metalPin)"/>
        <rect x="${w / 2 - 7}" y="${h - 7}" width="2.2" height="7" fill="url(#metalPin)"/>
        <rect x="${w / 2 + 4.8}" y="${h - 7}" width="2.2" height="7" fill="url(#metalPin)"/>
        <rect x="${w - 12.2}" y="${h - 7}" width="2.2" height="7" fill="url(#metalPin)"/>`;
    },

    /* ---- LCD1602 ---- */
    lcd1602(w = 118, h = 46) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="2" fill="#123a6b" stroke="#0b2547" stroke-width="1"/>
        <rect x="8" y="7" width="${w - 16}" height="24" rx="1" fill="#9fd08a" stroke="#5d8450" stroke-width="0.8"/>
        ${Array.from({ length: 16 }, (_, i) =>
          `<rect x="${12 + i * 6.1}" y="10" width="4.6" height="8" fill="#7fb56a"/><rect x="${12 + i * 6.1}" y="20" width="4.6" height="8" fill="#7fb56a"/>`).join('')}
        ${Array.from({ length: 4 }, (_, i) =>
          `<rect x="${8 + i * 8}" y="${h - 6}" width="2.2" height="6" fill="url(#metalPin)"/>`).join('')}`;
    },

    /* ---- NPN 三极管 (TO-92) ---- */
    transistor(w = 34, h = 44) {
      const cx = w / 2;
      return `${P.defs()}
        <rect x="${cx - 7}" y="${h - 16}" width="2.2" height="16" fill="url(#metalPin)"/>
        <rect x="${cx - 1.1}" y="${h - 16}" width="2.2" height="16" fill="url(#metalPin)"/>
        <rect x="${cx + 4.8}" y="${h - 16}" width="2.2" height="16" fill="url(#metalPin)"/>
        <path d="M ${cx - 11} ${h - 14} L ${cx - 11} 12 A 11 11 0 0 1 ${cx + 11} 12 L ${cx + 11} ${h - 14} Z"
              fill="url(#chipBody)" stroke="#101214" stroke-width="1"/>
        ${P.silk(cx, 20, 'S8050', 6.5)}`;
    },

    /* ---- 整流二极管 ---- */
    diode(w = 56, h = 22) {
      const cy = h / 2;
      return `${P.defs()}
        <rect x="0" y="${cy - 1.2}" width="18" height="2.4" fill="url(#metalPin)"/>
        <rect x="${w - 18}" y="${cy - 1.2}" width="18" height="2.4" fill="url(#metalPin)"/>
        <rect x="18" y="${cy - 5.5}" width="${w - 36}" height="11" rx="5" fill="#1d2126" stroke="#0e1013" stroke-width="0.8"/>
        <rect x="${w - 24}" y="${cy - 5.5}" width="3.4" height="11" fill="#c7cede"/>`;
    },

    /* ---- 5V 继电器 ---- */
    relay(w = 58, h = 48) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h - 8}" rx="3" fill="url(#relayBody)" stroke="#0b1c40" stroke-width="1"/>
        ${P.silk(w / 2, 14, 'SRD-05VDC', 6.5)}
        ${P.silk(w / 2, 24, '10A 250VAC', 6)}
        ${P.silk(w / 2, 33, 'SONGLE', 6)}
        <!-- 吸合指示灯（.sim-relay-on 激活） -->
        <circle class="pcb-relay-lamp" cx="${w - 9}" cy="9" r="3.2" fill="#ff5030" opacity="0.15"/>
        <circle class="pcb-relay-glow" cx="${w - 9}" cy="9" r="6" fill="#ff5030" opacity="0"/>
        ${Array.from({ length: 5 }, (_, i) =>
          `<rect x="${6 + i * 10}" y="${h - 8}" width="2.4" height="8" fill="url(#metalPin)"/>`).join('')}`;
    },
  };

  /* ============================================================
   * 开发板 SVG 工厂 — 真实板卡渲染
   * 每块板带：阻焊底色、丝印、物理特征（USB/天线/排针座）
   * ============================================================ */
  const Boards = {

    /* ---- Arduino Uno R3：经典青绿 PCB ---- */
    arduino_uno(w = 280, h = 200) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="8" fill="#00818a" stroke="#014d53" stroke-width="1.5"/>
        <rect x="0" y="0" width="${w}" height="${h}" rx="8" fill="none" stroke="rgba(232,230,217,.25)" stroke-width="0.8" stroke-dasharray="1 3"/>
        <!-- USB-B 座 -->
        <rect x="-2" y="34" width="34" height="42" rx="3" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        <rect x="6" y="42" width="20" height="26" rx="2" fill="#2c3338"/>
        <!-- 电源座 -->
        <rect x="-2" y="96" width="26" height="34" rx="3" fill="#1d2126" stroke="#0c0e11" stroke-width="1"/>
        <circle cx="13" cy="113" r="6.5" fill="#06080a"/>
        <!-- ATmega 芯片 -->
        <rect x="170" y="118" width="76" height="24" rx="2" fill="url(#chipBody)" stroke="#101214" stroke-width="1"/>
        ${P.silk(208, 134, 'ATMEGA328P', 6.5)}
        <!-- 晶振 -->
        <rect x="248" y="96" width="18" height="10" rx="4" fill="url(#metalPin)" stroke="#5d666c" stroke-width="0.7"/>
        <!-- 复位按钮 -->
        <rect x="238" y="12" width="16" height="12" rx="2" fill="#c7cede" stroke="#7b8794" stroke-width="0.8"/>
        <!-- 排针座 上下两排 -->
        ${[10, w - 20].map(y => `
          <rect x="34" y="${y}" width="${w - 78}" height="14" fill="#15181c"/>
          ${Array.from({ length: 10 }, (_, i) => `<rect x="${40 + i * 19}" y="${y + 3.5}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}`).join('')}
        <!-- 电源排 -->
        <rect x="34" y="${h - 34}" width="150" height="14" fill="#15181c"/>
        ${Array.from({ length: 8 }, (_, i) => `<rect x="${40 + i * 17.6}" y="${h - 30.5}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        <!-- 丝印 -->
        ${P.silk(w / 2 + 10, 58, 'ARDUINO', 15, 'middle')}
        ${P.silk(w / 2 + 10, 74, 'UNO R3', 9)}
        ${P.silk(w / 2 + 10, 92, 'www.arduino.cc', 5.5)}
        <!-- 意大利国旗 -->
        <rect x="${w / 2 - 22}" y="100" width="7" height="5" fill="#2e7d32"/>
        <rect x="${w / 2 - 15}" y="100" width="7" height="5" fill="#e8e6d9"/>
        <rect x="${w / 2 - 8}" y="100" width="7" height="5" fill="#b3221a"/>
        <!-- 固定孔 -->
        ${[[w - 14, 14], [w - 14, h - 14], [14, h - 14]].map(([x, y]) =>
          `<circle cx="${x}" cy="${y}" r="5" fill="#0a2419" stroke="rgba(232,230,217,.4)" stroke-width="1"/>`).join('')}`;
    },

    /* ---- Arduino Mega 2560 ---- */
    arduino_mega(w = 340, h = 240) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="8" fill="#00818a" stroke="#014d53" stroke-width="1.5"/>
        <rect x="-2" y="30" width="34" height="42" rx="3" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        <rect x="6" y="38" width="20" height="26" rx="2" fill="#2c3338"/>
        <rect x="-2" y="92" width="26" height="34" rx="3" fill="#1d2126" stroke="#0c0e11" stroke-width="1"/>
        <circle cx="13" cy="109" r="6.5" fill="#06080a"/>
        <rect x="150" y="140" width="110" height="34" rx="2" fill="url(#chipBody)" stroke="#101214" stroke-width="1"/>
        ${P.silk(205, 161, 'ATMEGA2560', 8)}
        <!-- 双排针 -->
        <rect x="40" y="10" width="${w - 90}" height="14" fill="#15181c"/>
        ${Array.from({ length: 14 }, (_, i) => `<rect x="${46 + i * 17.5}" y="13.5" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        <rect x="40" y="${h - 24}" width="${w - 90}" height="14" fill="#15181c"/>
        ${Array.from({ length: 14 }, (_, i) => `<rect x="${46 + i * 17.5}" y="${h - 20.5}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        <!-- 端部双排 -->
        <rect x="${w - 30}" y="40" width="14" height="${h - 90}" fill="#15181c"/>
        ${Array.from({ length: 9 }, (_, i) => `
          <rect x="${w - 26.5}" y="${46 + i * 17.5}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        ${P.silk(w / 2, 58, 'ARDUINO MEGA 2560', 13)}
        ${[[w - 14, 14], [w - 14, h - 14], [14, h - 14]].map(([x, y]) =>
          `<circle cx="${x}" cy="${y}" r="5" fill="#0a2419" stroke="rgba(232,230,217,.4)" stroke-width="1"/>`).join('')}`;
    },

    /* ---- Arduino Leonardo ---- */
    arduino_leonardo(w = 280, h = 200) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="8" fill="#00818a" stroke="#014d53" stroke-width="1.5"/>
        <!-- micro-USB -->
        <rect x="2" y="44" width="24" height="20" rx="3" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        <rect x="7" y="50" width="14" height="9" rx="2" fill="#2c3338"/>
        <rect x="-2" y="96" width="26" height="34" rx="3" fill="#1d2126" stroke="#0c0e11" stroke-width="1"/>
        <circle cx="13" cy="113" r="6.5" fill="#06080a"/>
        <rect x="170" y="118" width="76" height="24" rx="2" fill="url(#chipBody)" stroke="#101214" stroke-width="1"/>
        ${P.silk(208, 134, 'ATMEGA32U4', 6.5)}
        ${[10, w - 20].map(y => `
          <rect x="34" y="${y}" width="${w - 78}" height="14" fill="#15181c"/>
          ${Array.from({ length: 10 }, (_, i) => `<rect x="${40 + i * 19}" y="${y + 3.5}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}`).join('')}
        <rect x="34" y="${h - 34}" width="150" height="14" fill="#15181c"/>
        ${Array.from({ length: 8 }, (_, i) => `<rect x="${40 + i * 17.6}" y="${h - 30.5}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        ${P.silk(w / 2 + 10, 58, 'ARDUINO', 15)}
        ${P.silk(w / 2 + 10, 74, 'LEONARDO', 9)}
        ${[[w - 14, 14], [w - 14, h - 14], [14, h - 14]].map(([x, y]) =>
          `<circle cx="${x}" cy="${y}" r="5" fill="#0a2419" stroke="rgba(232,230,217,.4)" stroke-width="1"/>`).join('')}`;
    },

    /* ---- ESP32 DevKit V1：深黑板 + 金色蛇形天线 ---- */
    esp32(w = 280, h = 200) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="6" fill="#1b1e28" stroke="#0b0d14" stroke-width="1.5"/>
        <!-- 天线禁区蛇形 -->
        <g stroke="#c9a227" stroke-width="2" fill="none" opacity="0.95">
          <path d="M 14 12 h34 M 14 12 v10 h26 v-10 M 14 22 h34 M 14 22 v10 h26 v-10 M 14 32 h34"/>
        </g>
        <rect x="8" y="6" width="46" height="34" fill="none" stroke="rgba(232,230,217,.35)" stroke-width="0.8"/>
        ${P.silk(31, 50, 'ANT', 5.5)}
        <!-- 金属屏蔽罩 -->
        <rect x="60" y="8" width="70" height="52" rx="4" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        ${P.silk(95, 30, 'ESP32', 9)}
        ${P.silk(95, 44, 'WROOM-32', 6)}
        <!-- micro-USB -->
        <rect x="${w / 2 - 13}" y="${h - 22}" width="26" height="16" rx="3" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        <rect x="${w / 2 - 8}" y="${h - 16}" width="16" height="8" rx="2" fill="#2c3338"/>
        <!-- 双侧排针 -->
        <rect x="10" y="62" width="14" height="${h - 92}" fill="#15181c"/>
        ${Array.from({ length: 6 }, (_, i) => `<rect x="13.5" y="${68 + i * 17.4}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        <rect x="${w - 24}" y="62" width="14" height="${h - 92}" fill="#15181c"/>
        ${Array.from({ length: 6 }, (_, i) => `<rect x="${w - 20.5}" y="${68 + i * 17.4}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        <!-- EN / BOOT 按钮 -->
        <rect x="${w / 2 - 42}" y="${h - 20}" width="14" height="12" rx="2" fill="#c7cede" stroke="#7b8794" stroke-width="0.8"/>
        <rect x="${w / 2 + 28}" y="${h - 20}" width="14" height="12" rx="2" fill="#c7cede" stroke="#7b8794" stroke-width="0.8"/>
        ${P.silk(w / 2 - 35, h - 24, 'EN', 5)}
        ${P.silk(w / 2 + 35, h - 24, 'BOOT', 5)}
        ${P.silk(w / 2, 84, 'ESP32 DEVKIT V1', 10)}
        ${P.silk(w / 2, 98, 'WIFI + BT', 6.5)}`;
    },

    /* ---- ESP32-S3 DevKitC-1 ---- */
    esp32_s3(w = 280, h = 240) {
      return `${P.defs()}
        <rect x="0" y="0" width="${w}" height="${h}" rx="6" fill="#1b1e28" stroke="#0b0d14" stroke-width="1.5"/>
        <g stroke="#c9a227" stroke-width="2" fill="none" opacity="0.95">
          <path d="M 14 12 h34 M 14 12 v10 h26 v-10 M 14 22 h34 M 14 22 v10 h26 v-10 M 14 32 h34"/>
        </g>
        <rect x="60" y="8" width="70" height="52" rx="4" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        ${P.silk(95, 30, 'ESP32-S3', 8.5)}
        ${P.silk(95, 44, 'WROOM-1', 6)}
        <!-- 双 Type-C -->
        <rect x="${w / 2 - 30}" y="${h - 20}" width="24" height="14" rx="6" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        <rect x="${w / 2 + 8}" y="${h - 20}" width="24" height="14" rx="6" fill="url(#usbMetal)" stroke="#525c63" stroke-width="1"/>
        <rect x="10" y="62" width="14" height="${h - 100}" fill="#15181c"/>
        ${Array.from({ length: 7 }, (_, i) => `<rect x="13.5" y="${68 + i * 17.2}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        <rect x="${w - 24}" y="62" width="14" height="${h - 100}" fill="#15181c"/>
        ${Array.from({ length: 7 }, (_, i) => `<rect x="${w - 20.5}" y="${68 + i * 17.2}" width="7" height="7" fill="#3a4046" stroke="#0b0d0f" stroke-width="0.6"/>`).join('')}
        ${P.silk(w / 2, 84, 'ESP32-S3-DevKitC-1', 9)}
        ${P.silk(w / 2, 98, 'WiFi 6 / BLE 5', 6.5)}
        <circle cx="${w - 16}" cy="16" r="4" fill="#3ddc84" opacity="0.9"/>
        ${P.silk(w - 30, 19, 'RGB', 5)}`;
    },

    /* ---- STC89C52RC：直接渲染 DIP-40 芯片本体 ---- */
    stc89c52(w = 200, h = 400) {
      const bw = 84, bh = 320;
      const x0 = (w - bw) / 2, y0 = (h - bh) / 2;
      return `${P.defs()}
        <!-- DIP-40 塑封本体 -->
        <rect x="${x0}" y="${y0}" width="${bw}" height="${bh}" rx="4" fill="url(#chipBody)" stroke="#0e1013" stroke-width="1.2"/>
        <!-- 1 脚定位凹口 -->
        <path d="M ${x0 + bw / 2 - 7} ${y0} a7 7 0 0 0 14 0 Z" fill="#0e2f21"/>
        <circle cx="${x0 + 8}" cy="${y0 + 14}" r="2.6" fill="rgba(232,230,217,.5)"/>
        <!-- 丝印 -->
        ${P.silk(x0 + bw / 2, y0 + 42, 'STC', 13)}
        ${P.silk(x0 + bw / 2, y0 + 58, '89C52RC', 9)}
        ${P.silk(x0 + bw / 2, y0 + 74, '40I-PDIP40', 7)}
        ${P.silk(x0 + bw / 2, y0 + bh - 40, '8051 CORE', 7)}
        ${P.silk(x0 + bw / 2, y0 + bh - 26, '5V  12MHz', 6)}
        <!-- 引脚（左右各 20） -->
        ${Array.from({ length: 20 }, (_, i) => `
          <rect x="${x0 - 12}" y="${y0 + 8 + i * ((bh - 24) / 19)}" width="12" height="4" fill="url(#metalPin)"/>
          <rect x="${x0 + bw}" y="${y0 + 8 + i * ((bh - 24) / 19)}" width="12" height="4" fill="url(#metalPin)"/>`).join('')}`;
    },
  };

  /* ============ 导出 ============ */
  window.PCBSkin = {
    THEME,
    /** 元件 SVG：返回字符串 */
    component(type, w, h) {
      const fn = Components[type];
      return fn ? fn(w, h) : null;
    },
    /** 开发板 SVG */
    board(type, w, h) {
      const fn = Boards[type];
      return fn ? fn(w, h) : null;
    },
    has(type) { return !!Components[type] || !!Boards[type]; },
  };
})();
