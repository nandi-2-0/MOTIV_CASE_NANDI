import React, { useEffect, useRef } from 'react';

const DURATION = 1280;
const TAKEOFF = 0.27;
const SPACING = 170;
const SURFACE = 158;

const LEG_SPECS = [
  ['frontNear', [140, 103], false, '#e47b36', '#684130', [
    [0, 158, 0, 4], [0.10, 141, 0, 10], [0.18, 127.4, 0, 13], [0.29, 124, 13, 16],
    [0.49, 143, 23, 17], [0.70, 158, 17, 12], [0.88, 169, 7, 5], [1, 158, 0, 4],
  ]],
  ['frontFar', [147, 103], false, '#b96032', '#5b3b2c', [
    [0, 140, 5, 8], [0.045, 140, 0, 7], [0.15, 122.15, 0, 11], [0.26, 126, 12, 16],
    [0.46, 134, 25, 17], [0.67, 149, 21, 13], [0.87, 155, 12, 8], [1, 140, 5, 8],
  ]],
  ['rearNear', [93, 102], true, '#d76c30', '#694331', [
    [0, 105, 14, 9], [0.095, 105, 0, 13], [0.18, 90.55, 0, 16], [0.27, 75.25, 0, 7],
    [0.40, 73, 3, 7], [0.60, 92, 16, 14], [0.82, 112, 21, 14], [1, 105, 14, 9],
  ]],
  ['rearFar', [89, 104], true, '#ad542d', '#60402f', [
    [0, 93, 15, 9], [0.125, 97, 0, 13], [0.24, 77.45, 0, 8], [0.39, 69, 11, 8],
    [0.57, 82, 20, 12], [0.78, 99, 26, 13], [1, 93, 15, 9],
  ]],
];

const mix = (a, b, amount) => a + (b - a) * amount;
const ease = (t) => t * t * (3 - 2 * t);
const point = ([x, y]) => `${x.toFixed(2)} ${y.toFixed(2)}`;

function sample(poses, phase) {
  const next = poses.findIndex((pose, index) => index > 0 && pose[0] >= phase);
  const [start, end] = [poses[next - 1], poses[next]];
  const t = (phase - start[0]) / (end[0] - start[0]);
  const planted = start[2] === 0 && end[2] === 0;
  return [
    mix(start[1], end[1], planted ? t : ease(t)),
    mix(start[2], end[2], t),
    mix(start[3], end[3], ease(t)),
  ];
}

function drawLeg(spec, x, y, bend) {
  const [hipX, hipY] = spec.joint;
  const ankle = [x, y - 5];
  const elbow = [mix(hipX, x, 0.48) - bend, mix(hipY, ankle[1], 0.60)];
  const knee = [mix(hipX, x, 0.32) + bend * 0.62, mix(hipY, ankle[1], 0.43)];
  const hock = [mix(hipX, x, 0.69) - bend * 0.64, mix(hipY, ankle[1], 0.73)];
  const joints = spec.rear ? [[hipX, hipY], knee, hock, ankle] : [[hipX, hipY], elbow, ankle];
  const widths = spec.rear ? [9, 7.7, 4.2, 3.2] : [6.8, 4.5, 3.1];
  const edge = (direction) => joints.map(([jx, jy], i) => {
    const before = joints[Math.max(0, i - 1)];
    const after = joints[Math.min(joints.length - 1, i + 1)];
    const dx = after[0] - before[0];
    const dy = after[1] - before[1];
    const size = Math.hypot(dx, dy) || 1;
    return [jx + direction * dy / size * widths[i], jy - direction * dx / size * widths[i]];
  });
  const rim = edge(1).concat(edge(-1).reverse());
  const midpoint = (a, b) => [mix(a[0], b[0], 0.5), mix(a[1], b[1], 0.5)];
  const outline = rim.map((p, i) => `Q${point(p)} ${point(midpoint(p, rim[(i + 1) % rim.length]))}`);
  spec.leg.setAttribute('d', `M${point(midpoint(rim.at(-1), rim[0]))} ${outline.join(' ')} Z`);
  spec.paw.setAttribute('d', `M${point([x - 3.5, y - 7])
  } Q${point([x, y - 8])} ${point([x + 3, y - 6])
  } Q${point([x + 9, y - 5])} ${point([x + 8, y - 2])
  } Q${point([x + 8, y])} ${point([x + 4, y])
  } H${x - 2} Q${point([x - 5, y])} ${point([x - 4, y - 4])} Z`);
}

/** Анимация лисы из public/fox-jumping.html — индикатор ожидания ответа агента. */
export default function FoxJumping({ className = '' }) {
  const rootRef = useRef(null);

  useEffect(() => {
    const root = rootRef.current;
    if (!root) return undefined;

    const ground = root.querySelector('#fox-ground');
    const fox = root.querySelector('.fox-anim');
    const tail = root.querySelector('.fox-tail');
    const head = root.querySelector('.fox-head');
    const eye = root.querySelector('.fox-eye');
    const body = root.querySelector('.fox-body');
    if (!ground || !fox || !tail || !head || !eye || !body) return undefined;

    const legSpecs = LEG_SPECS.map(([id, joint, rear, fur, sock, poses]) => {
      const group = root.querySelector(`#fox-${id}`);
      const [leg, paw] = group.children;
      leg.setAttribute('fill', fur);
      paw.setAttribute('fill', sock);
      return { joint, rear, leg, paw, poses };
    });

    const draw = (phase) => {
      const air = Math.max(0, (phase - TAKEOFF) / (1 - TAKEOFF));
      const lift = 4 * 53 * air * (1 - air);
      const crouch = phase < TAKEOFF ? 8 * Math.sin((Math.PI * phase) / TAKEOFF) ** 2 : 0;
      const rock = phase < TAKEOFF
        ? mix(5, -12, ease(phase / TAKEOFF))
        : mix(-12, 5, air);
      const shift = 8 * Math.sin(Math.PI * phase);
      const drop = 14 + crouch - lift;

      ground.setAttribute('transform', `translate(${-28 - SPACING * phase} 0)`);
      fox.setAttribute('transform', `translate(${shift} ${drop})`);
      body.setAttribute('transform', `rotate(${rock} 118 99)`);
      tail.setAttribute('transform', `rotate(${rock * 0.65 + 5 * Math.sin(2 * Math.PI * phase)} 73 85)`);
      head.setAttribute('transform', `rotate(${-rock * 0.48} 147 80)`);

      for (const spec of legSpecs) {
        const [x, clearance, bend] = sample(spec.poses, phase);
        const angle = (rock * Math.PI) / 180;
        const dx = spec.joint[0] - 118;
        const dy = spec.joint[1] - 99;
        const joint = [
          118 + dx * Math.cos(angle) - dy * Math.sin(angle),
          99 + dx * Math.sin(angle) + dy * Math.cos(angle),
        ];
        drawLeg({ ...spec, joint }, x - shift, SURFACE - clearance - lift - drop, bend);
      }
    };

    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let frame;

    const play = (start) => {
      const tick = (time) => {
        const elapsed = time - start;
        draw((elapsed % DURATION) / DURATION);
        const blink = Math.max(0.18, Math.min(1, Math.abs((elapsed % 4730) - 2820) / 75));
        eye.setAttribute('transform', `translate(0 84) scale(1 ${blink}) translate(0 -84)`);
        frame = requestAnimationFrame(tick);
      };
      frame = requestAnimationFrame(tick);
    };

    const updateMotion = () => {
      cancelAnimationFrame(frame);
      eye.removeAttribute('transform');
      if (reducedMotion.matches) draw(0.145);
      else play(performance.now());
    };

    updateMotion();
    reducedMotion.addEventListener('change', updateMotion);
    return () => {
      cancelAnimationFrame(frame);
      reducedMotion.removeEventListener('change', updateMotion);
    };
  }, []);

  return (
    <div className={`fox-waiting ${className}`.trim()} role="status" aria-label="Ассистент думает">
      <svg
        ref={rootRef}
        className="fox-waiting-svg"
        viewBox="0 0 360 200"
        aria-hidden="true"
      >
        <defs>
          <clipPath id="fox-scene">
            <rect x="0" y="0" width="360" height="200" />
          </clipPath>
        </defs>
        <g clipPath="url(#fox-scene)">
          <g id="fox-ground">
            <g id="fox-platform">
              <path d="M109 166Q112 160 121 160H203Q211 160 215 166L208 174Q204 178 195 178H129Q120 177 116 173Z" fill="#b67a50" />
              <path d="M109 166Q112 158 122 158H201Q212 158 215 166Z" fill="#8dab70" />
              <path d="m127 158 3-5 3 5m60 0 3-4 2 4" fill="none" stroke="#8dab70" strokeWidth="2" strokeLinecap="round" />
            </g>
            <use href="#fox-platform" x="170" />
            <use href="#fox-platform" x="-170" />
            <use href="#fox-platform" x="340" />
          </g>
          <g className="fox-anim" transform="translate(0 0)">
            <g className="fox-tail">
              <path d="M81 93C53 102 30 88 30 61c11 9 21 9 31 7 11 0 20 7 28 16Z" fill="#d96b30" />
              <path d="M30 61c9 8 18 9 27 8-2 12-9 19-19 20-5-7-8-16-8-28Z" fill="#fff1dc" />
            </g>
            <g id="fox-rearFar"><path /><path /></g>
            <g id="fox-frontFar"><path /><path /></g>
            <g className="fox-body">
              <path d="M71 88C75 73 91 68 111 70c20 2 35 5 43 18 5 8 3 18-3 23-10 9-27 12-43 10-19-2-34-10-37-22-1-4-1-7 0-11Z" fill="#e77c35" />
              <path d="M86 108c13 10 39 15 57 3-6 10-17 13-29 12-12-1-23-6-28-15Z" fill="#f7c18e" />
            </g>
            <g id="fox-rearNear" transform="translate(0 0)"><path /><path /></g>
            <g id="fox-frontNear" transform="translate(0 0)"><path /><path /></g>
            <g className="fox-head">
              <path d="M133 79 135 53 150 66c10-4 21-2 27 3l14-10-2 24c6 8 5 18-1 24-7 8-22 10-35 5-15-6-23-20-20-33Z" fill="#e77c35" />
              <path d="m138 60 8 8-9 3Zm47 5-8 8 8 4Z" fill="#9a4c30" />
              <path d="M137 93c5 7 12 10 19 9 5 6 13 9 23 7 6-1 11-5 13-10-1 11-9 17-18 18-17 2-32-8-37-24Z" fill="#fff1dc" />
              <circle className="fox-eye" cx="168" cy="84" r="3" fill="#51352c" />
              <path d="M190 95c4 0 6 2 5 4-1 3-4 3-7 2Z" fill="#51352c" />
              <path d="M177 103q3 4 7 2" fill="none" stroke="#b87553" strokeWidth="1.7" strokeLinecap="round" />
              <circle cx="158" cy="95" r="3.5" fill="#f4a17b" opacity=".55" />
            </g>
          </g>
        </g>
      </svg>
    </div>
  );
}
