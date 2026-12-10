// Tastatură pe ecran (layout RO cu diacritice) pentru kiosk-ul touch fără tastatură fizică.
import { icon } from './icons.js';

const ROWS = [
  ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'],
  ['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p'],
  ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l', 'ă'],
  ['{shift}', 'z', 'x', 'c', 'v', 'b', 'n', 'm', 'ș', 'ț', '{bksp}'],
  ['{hide}', 'â', 'î', ',', '{space}', '.', '-', '{enter}'],
];

const STORAGE_KEY = 'edgeguard.osk';
const TEXT_TYPES = new Set(['text', 'search', 'email', 'url', 'tel', 'password', 'number']);

export const osk = {
  el: null,
  stage: null,
  target: null,
  shift: false,

  get enabled() {
    const v = localStorage.getItem(STORAGE_KEY);
    if (v === null) return matchMedia('(pointer: coarse)').matches;
    return v === '1';
  },
  set enabled(on) {
    localStorage.setItem(STORAGE_KEY, on ? '1' : '0');
    if (!on) this.hide();
  },

  init(el, stage) {
    this.el = el;
    this.stage = stage;
    document.addEventListener('focusin', (e) => {
      const t = e.target;
      const isText = (t.tagName === 'INPUT' && TEXT_TYPES.has(t.type)) || t.tagName === 'TEXTAREA';
      if (isText && this.enabled && !t.dataset.noOsk) this.show(t);
    });
    document.addEventListener('osk:hide', () => this.hide());
    // Butoanele tastaturii nu trebuie să fure focusul din câmp.
    el.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      const b = e.target.closest('button[data-k]');
      if (b) this.press(b.dataset.k);
    });
  },

  render() {
    this.el.innerHTML = ROWS.map((row) => `<div class="krow">${row.map((k) => {
      switch (k) {
        case '{shift}': return `<button data-k="${k}" class="wide ${this.shift ? 'on' : ''}">${icon('shift')}</button>`;
        case '{bksp}': return `<button data-k="${k}" class="wide">${icon('backspace')}</button>`;
        case '{space}': return `<button data-k="${k}" class="space">spațiu</button>`;
        case '{enter}': return `<button data-k="${k}" class="wide accent">Gata</button>`;
        case '{hide}': return `<button data-k="${k}" class="wide">${icon('chevronDown')}</button>`;
        default: return `<button data-k="${k}">${this.shift ? k.toUpperCase() : k}</button>`;
      }
    }).join('')}</div>`).join('');
  },

  show(target) {
    this.target = target;
    this.render();
    this.el.hidden = false;
    this.stage.classList.add('osk-open');
    setTimeout(() => target.scrollIntoView({ block: 'center', behavior: 'smooth' }), 50);
  },

  hide() {
    if (!this.el) return;
    this.el.hidden = true;
    this.stage.classList.remove('osk-open');
    this.target = null;
  },

  insert(text) {
    const t = this.target;
    if (!t) return;
    const start = t.selectionStart ?? t.value.length;
    const end = t.selectionEnd ?? t.value.length;
    t.setRangeText(text, start, end, 'end');
    t.dispatchEvent(new Event('input', { bubbles: true }));
  },

  press(k) {
    const t = this.target;
    if (!t) return;
    if (k === '{hide}') { t.blur(); this.hide(); return; }
    if (k === '{shift}') { this.shift = !this.shift; this.render(); return; }
    if (k === '{space}') { this.insert(' '); return; }
    if (k === '{bksp}') {
      const s = t.selectionStart ?? t.value.length;
      const e = t.selectionEnd ?? t.value.length;
      if (s === e && s > 0) t.setRangeText('', s - 1, e, 'end');
      else if (s !== e) t.setRangeText('', s, e, 'end');
      t.dispatchEvent(new Event('input', { bubbles: true }));
      return;
    }
    if (k === '{enter}') {
      if (t.tagName === 'TEXTAREA' && this.shift) { this.insert('\n'); return; }
      t.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      t.blur();
      this.hide();
      return;
    }
    this.insert(this.shift ? k.toUpperCase() : k);
    if (this.shift) { this.shift = false; this.render(); }
  },
};
