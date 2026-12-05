const duration = 1280;
const takeoff = 0.27;
const spacing = 170;
const surface = 158;
const ground = document.querySelector('#ground');
const fox = document.querySelector('.fox');
const tail = document.querySelector('.tail');
const head = document.querySelector('.head');
const eye = document.querySelector('.eye');
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');

// Each row gives phase, paw position on screen, clearance, and joint bend.
const legSpecs = [
  ['frontNear', [140, 103], false, '#e47b36', '#684130', [
    [0,158,0,4], [.10,141,0,10], [.18,127.4,0,13], [.29,124,13,16],
    [.49,143,23,17], [.70,158,17,12], [.88,169,7,5], [1,158,0,4]
  ]],
  ['frontFar', [147, 103], false, '#b96032', '#5b3b2c', [
    [0,140,5,8], [.045,140,0,7], [.15,122.15,0,11], [.26,126,12,16],
    [.46,134,25,17], [.67,149,21,13], [.87,155,12,8], [1,140,5,8]
  ]],
  ['rearNear', [93, 102], true, '#d76c30', '#694331', [
    [0,105,14,9], [.095,105,0,13], [.18,90.55,0,16], [.27,75.25,0,7],
    [.40,73,3,7], [.60,92,16,14], [.82,112,21,14], [1,105,14,9]
  ]],
  ['rearFar', [89, 104], true, '#ad542d', '#60402f', [
    [0,93,15,9], [.125,97,0,13], [.24,77.45,0,8], [.39,69,11,8],
    [.57,82,20,12], [.78,99,26,13], [1,93,15,9]
  ]]
].map(([id, joint, rear, fur, sock, poses]) => {
  const [leg, paw] = document.getElementById(id).children;
  leg.setAttribute('fill', fur);
  paw.setAttribute('fill', sock);
  return { joint, rear, leg, paw, poses };
});

const mix = (a, b, amount) => a + (b - a) * amount;
const ease = t => t * t * (3 - 2 * t);

function sample(poses, phase) {
  const next = poses.findIndex((pose, index) => index > 0 && pose[0] >= phase);
  const [start, end] = [poses[next - 1], poses[next]];
  const t = (phase - start[0]) / (end[0] - start[0]);
  const planted = start[2] === 0 && end[2] === 0;
  return [
    mix(start[1], end[1], planted ? t : ease(t)),
    mix(start[2], end[2], t),
    mix(start[3], end[3], ease(t))
  ];
}

const point = ([x, y]) => x.toFixed(2) + ' ' + y.toFixed(2);

function drawLeg(spec, x, y, bend) {
  const [hipX, hipY] = spec.joint;
  const ankle = [x, y - 5];
  const elbow = [mix(hipX, x, .48) - bend, mix(hipY, ankle[1], .60)];
  const knee = [mix(hipX, x, .32) + bend * .62, mix(hipY, ankle[1], .43)];
  const hock = [mix(hipX, x, .69) - bend * .64, mix(hipY, ankle[1], .73)];
  const joints = spec.rear ? [[hipX, hipY], knee, hock, ankle] : [[hipX, hipY], elbow, ankle];
  const widths = spec.rear ? [9, 7.7, 4.2, 3.2] : [6.8, 4.5, 3.1];
  const edge = direction => joints.map(([jx, jy], i) => {
    const before = joints[Math.max(0, i - 1)];
    const after = joints[Math.min(joints.length - 1, i + 1)];
    const dx = after[0] - before[0];
    const dy = after[1] - before[1];
    const size = Math.hypot(dx, dy) || 1;
    return [jx + direction * dy / size * widths[i], jy - direction * dx / size * widths[i]];
  });
  const rim = edge(1).concat(edge(-1).reverse());
  const midpoint = (a, b) => [mix(a[0], b[0], .5), mix(a[1], b[1], .5)];
  const outline = rim.map((p, i) => 'Q' + point(p) + ' ' + point(midpoint(p, rim[(i+1) % rim.length])));
  spec.leg.setAttribute('d', 'M' + point(midpoint(rim.at(-1), rim[0])) + ' ' + outline.join(' ') + ' Z');
  spec.paw.setAttribute('d', 'M' + point([x-3.5,y-7]) +
    ' Q' + point([x,y-8]) + ' ' + point([x+3,y-6]) +
    ' Q' + point([x+9,y-5]) + ' ' + point([x+8,y-2]) +
    ' Q' + point([x+8,y]) + ' ' + point([x+4,y]) +
    ' H' + (x-2) + ' Q' + point([x-5,y]) + ' ' + point([x-4,y-4]) + ' Z');
}

function draw(phase) {
  const air = Math.max(0, (phase - takeoff) / (1 - takeoff));
  const lift = 4 * 53 * air * (1 - air);
  const crouch = phase < takeoff ? 8 * Math.sin(Math.PI * phase / takeoff) ** 2 : 0;
  const rock = phase < takeoff
    ? mix(5, -12, ease(phase / takeoff))
    : mix(-12, 5, air);
  const shift = 8 * Math.sin(Math.PI * phase);
  const drop = 14 + crouch - lift;

  ground.setAttribute('transform', 'translate(' + (-28 - spacing * phase) + ' 0)');
  fox.setAttribute('transform', 'translate(' + shift + ' ' + drop + ')');
  // Rotate the shoulders and hips while letting planted paws travel with the platform.
  const body = fox.querySelector('.body');
  body.setAttribute('transform', 'rotate(' + rock + ' 118 99)');
  tail.setAttribute('transform', 'rotate(' + (rock * .65 + 5 * Math.sin(2 * Math.PI * phase)) + ' 73 85)');
  head.setAttribute('transform', 'rotate(' + (-rock * .48) + ' 147 80)');
  for (const spec of legSpecs) {
    const [x, clearance, bend] = sample(spec.poses, phase);
    const angle = rock * Math.PI / 180;
    const dx = spec.joint[0] - 118;
    const dy = spec.joint[1] - 99;
    const joint = [118 + dx * Math.cos(angle) - dy * Math.sin(angle), 99 + dx * Math.sin(angle) + dy * Math.cos(angle)];
    drawLeg({ ...spec, joint }, x - shift, surface - clearance - lift - drop, bend);
  }
}

if (new URLSearchParams(location.search).has('phase')) {
  const phase = Number(new URLSearchParams(location.search).get('phase'));
  draw(Number.isFinite(phase) ? Math.min(1, Math.max(0, phase)) : 0);
} else {
  let frame;
  function play(start) {
    const tick = time => {
      const elapsed = time - start;
      draw((elapsed % duration) / duration);
      const blink = Math.max(.18, Math.min(1, Math.abs(elapsed % 4730 - 2820) / 75));
      eye.setAttribute('transform', 'translate(0 84) scale(1 ' + blink + ') translate(0 -84)');
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
  }
  function updateMotion() {
    cancelAnimationFrame(frame);
    eye.removeAttribute('transform');
    if (reducedMotion.matches) draw(.145);
    else play(performance.now());
  }
  updateMotion();
  reducedMotion.addEventListener('change', updateMotion);
}
