// 3D contribution waterfall and scroll-linked motion.
// Every label shows a figure from the server's verified comparison; JavaScript only does geometry.

const reduced = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function cuboid(kind, left, bottom, width, height) {
  const box = el('div', 'cub cub-' + kind);
  Object.assign(box.style, {left: left + 'px', bottom: bottom + 'px', width: width + 'px', height: Math.max(height, 2) + 'px'});
  box.append(el('i', 'face front'), el('i', 'face top'), el('i', 'face side'));
  return box;
}

/**
 * Baseline CPA, one step per campaign contribution, the stated remainder, then current CPA.
 * figures: comparison.figures from the server. Returns the scene element.
 */
export function buildWaterfall(figures, currency) {
  const format = new Intl.NumberFormat(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const signed = new Intl.NumberFormat(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero'});
  const steps = [{kind: 'base', name: 'Baseline CPA', value: figures.baseline.cpa, total: true}];
  for (const item of figures.contributions) {
    steps.push({kind: item.contribution >= 0 ? 'up' : 'down', name: item.name, value: item.contribution});
  }
  if (Number.isFinite(figures.remainder) && Math.abs(figures.remainder) >= 0.005) {
    steps.push({kind: 'rest', name: 'Remainder', value: figures.remainder});
  }
  steps.push({kind: 'current', name: 'Current CPA', value: figures.current.cpa, total: true});

  // Geometry only: running position of each step so the bars connect.
  let running = 0;
  const spans = steps.map(step => {
    const from = step.total ? 0 : running;
    const to = step.total ? step.value : running + step.value;
    running = step.total ? step.value : to;
    return {...step, low: Math.min(from, to), high: Math.max(from, to), end: to};
  });
  const top = Math.max(...spans.map(s => s.high)) || 1;
  const width = 46, gap = 62, chart = 200;
  const scale = chart / top;

  const scene = el('div', 'wf-scene');
  const stage = el('div', 'wf-stage');
  stage.style.width = (steps.length * (width + gap) - gap) + 'px';
  const floor = el('div', 'wf-floor');
  stage.append(floor);
  spans.forEach((span, index) => {
    const left = index * (width + gap);
    const box = cuboid(span.kind, left, span.low * scale, width, (span.high - span.low) * scale);
    box.style.setProperty('--n', index);
    const value = el('span', 'wf-value', span.total ? [currency, format.format(span.value)].filter(Boolean).join(' ') : signed.format(span.value));
    const name = el('span', 'wf-name', span.name);
    name.style.bottom = -(span.low * scale) + 'px';
    box.append(value, name);
    stage.append(box);
    if (index < spans.length - 1) {
      const link = el('i', 'wf-link');
      Object.assign(link.style, {left: (left + width) + 'px', bottom: (span.end * scale) + 'px', width: gap + 'px'});
      stage.append(link);
    }
  });
  scene.append(stage);
  return scene;
}

/** Reveal-on-scroll for any element with .reveal, including ones added later. */
const revealer = typeof IntersectionObserver === 'function'
  ? new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add('is-in');
          revealer.unobserve(entry.target);
        }
      }
    }, {rootMargin: '0px 0px -8% 0px', threshold: 0.12})
  : null;

export function reveal(node) {
  if (!node) return;
  node.classList.add('reveal');
  if (!revealer || reduced()) node.classList.add('is-in');
  else revealer.observe(node);
}

/** Map an element's travel through the viewport to 0..1. */
function progress(node, start = 1, end = 0) {
  const box = node.getBoundingClientRect();
  const view = innerHeight;
  const from = view * start, to = view * end - box.height;
  return Math.min(1, Math.max(0, (from - box.top) / (from - to)));
}

export function initMotion() {
  const root = document.documentElement;
  const intro = document.getElementById('intro');
  const steps = [...document.querySelectorAll('.step')];
  let queued = false;

  function frame() {
    queued = false;
    // Scale each waterfall to fit its column, leaving room for the labels that hang past the outer bars.
    for (const scene of document.querySelectorAll('.summary .wf-scene')) {
      const stage = scene.querySelector('.wf-stage');
      if (stage?.offsetWidth) scene.style.setProperty('--fit', Math.min(1, (scene.clientWidth - 96) / stage.offsetWidth).toFixed(3));
    }
    if (reduced()) {
      root.style.setProperty('--stack-p', '0.55');
      return;
    }
    if (intro && intro.offsetParent !== null) {
      root.style.setProperty('--stack-p', progress(intro, 0.9, 0.35).toFixed(3));
    }
    for (const scene of document.querySelectorAll('.summary .wf-scene')) {
      scene.style.setProperty('--tilt', progress(scene, 1, 0).toFixed(3));
    }
  }
  function schedule() {
    if (!queued) {
      queued = true;
      requestAnimationFrame(frame);
    }
  }
  addEventListener('scroll', schedule, {passive: true});
  addEventListener('resize', schedule);
  matchMedia('(prefers-reduced-motion: reduce)').addEventListener('change', schedule);

  // The step nearest the middle of the screen lights its plate in the source stack.
  if (typeof IntersectionObserver === 'function') {
    const active = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          const index = entry.target.dataset.step;
          steps.forEach(step => step.classList.toggle('is-active', step.dataset.step === index));
          root.style.setProperty('--stack-active', index);
          document.getElementById('stack')?.setAttribute('data-active', index);
        }
      }
    }, {rootMargin: '-45% 0px -45% 0px'});
    steps.forEach(step => active.observe(step));
  }
  for (const node of document.querySelectorAll('.hero, .step')) reveal(node);
  schedule();
  return schedule;
}
