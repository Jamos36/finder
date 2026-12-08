// Shared UI pieces: live regions, toasts, banners, menus, chips.
import { h, icon, clear, srOnly } from './dom.js';
import { ROUTING, STATUS, TRIGGER } from './labels.js';
import { isMe } from './state.js';

// ---------------------------------------------------------------- live regions

export function announce(text, assertive = false) {
  const el = document.getElementById(assertive ? 'live-assertive' : 'live-polite');
  if (!el) return;
  el.textContent = '';
  // A new text node after a tick makes screen readers re-announce identical text.
  setTimeout(() => { el.textContent = text; }, 30);
}

// ---------------------------------------------------------------- toasts

export function toast(message, link) {
  const region = document.getElementById('toasts');
  const close = h('button', { type: 'button', class: 'toast__close', 'aria-label': 'Dismiss' }, '×');
  const el = h('div', { class: 'toast' },
    h('span', null, message),
    link ? h('a', { href: link.href, onclick: () => el.remove() }, link.label) : null,
    close);
  close.addEventListener('click', () => el.remove());
  region.replaceChildren(el); // one at a time, so toasts never pile over the case
  announce(link ? `${message} ${link.label}.` : message);
  setTimeout(() => el.remove(), link ? 9000 : 6000);
}

// ---------------------------------------------------------------- banners

const BANNER_ICON = { danger: 'alert', warn: 'alert', info: 'info', neutral: 'doc', lock: 'lock' };

/**
 * banner({kind: 'danger'|'warn'|'info'|'neutral', icon, title, body: [nodes|strings], actions: [buttons], role})
 */
export function banner({ kind = 'neutral', iconName, title, body, actions, role, id }) {
  const cls = kind === 'neutral' ? 'banner' : `banner banner--${kind}`;
  return h('div', { class: cls, role: role || null, id: id || null },
    icon(iconName || BANNER_ICON[kind] || 'info'),
    h('div', { class: 'banner__text' }, title ? h('strong', null, title) : null, title && body ? ' ' : null, body),
    actions && actions.length ? h('div', { class: 'banner__actions' }, actions) : null);
}

// ---------------------------------------------------------------- chips and tags

export function routingChip(target) {
  const r = ROUTING[target];
  if (!r) return null;
  return h('span', { class: `chip ${r.cls}` }, icon(r.glyph), r.label);
}

export function statusTag(status, assignee) {
  const s = STATUS[status] || { label: status, cls: '' };
  let label = s.label;
  if (status === 'assigned') label = `In review · ${assignee ? (isMe(assignee) ? 'you' : assignee) : 'no one'}`;
  return h('span', { class: `status ${s.cls}` }, label);
}

export function triggerTag(path, long = false) {
  const t = TRIGGER[path] || { short: path, long: path, glyph: 'info' };
  return h('span', { class: 'trigger' }, icon(t.glyph), long ? t.long : t.short);
}

export function spkChip(name, order, lg = false) {
  const idx = name ? order.indexOf(name) : -1;
  const letter = name ? String(name).trim().charAt(0).toUpperCase() || '?' : '?';
  return h('span', {
    class: lg ? 'spk spk--lg' : 'spk',
    'data-i': idx >= 0 && idx < 4 ? String(idx + 1) : null,
    'aria-hidden': 'true',
  }, letter);
}

export function speakerName(name) {
  return name || 'Unknown speaker';
}

// ---------------------------------------------------------------- skeletons

export function skel(width, height = 14, extra = '') {
  return h('div', { class: `skel ${extra}`, style: `width:${width};height:${height}px` });
}

// ---------------------------------------------------------------- menus

let openMenu = null;

export function closeMenus() {
  if (openMenu) openMenu.close(false);
}

/**
 * A "More" style menu button. items: [{label, onSelect, cls}]
 */
export function menuButton({ label, ariaLabel, items, btnClass = 'btn btn--quiet', align = 'left', up = false, contentNode }) {
  const wrap = h('div', { class: 'menu-wrap' });
  const btn = h('button', {
    type: 'button', class: btnClass, 'aria-haspopup': 'menu', 'aria-expanded': 'false',
    'aria-label': ariaLabel || null,
  }, contentNode || label);
  const menu = h('div', { class: `menu menu--${align}${up ? ' menu--up' : ''}`, role: 'menu', hidden: true });
  for (const it of items) {
    const mi = h('button', { type: 'button', role: 'menuitem', class: `menu__item ${it.cls || ''}`, tabindex: '-1' }, it.label);
    mi.addEventListener('click', () => { api.close(true); it.onSelect(btn); });
    menu.append(mi);
  }
  const visibleItems = () => [...menu.querySelectorAll('[role="menuitem"]')].filter((el) => el.offsetParent !== null);
  const api = {
    open() {
      closeMenus();
      menu.hidden = false;
      btn.setAttribute('aria-expanded', 'true');
      openMenu = api;
      const first = visibleItems()[0];
      if (first) first.focus();
    },
    close(focusBtn) {
      menu.hidden = true;
      btn.setAttribute('aria-expanded', 'false');
      if (openMenu === api) openMenu = null;
      if (focusBtn) btn.focus();
    },
  };
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (menu.hidden) api.open(); else api.close(false);
  });
  menu.addEventListener('keydown', (e) => {
    const list = visibleItems();
    const i = list.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); list[(i + 1) % list.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); list[(i - 1 + list.length) % list.length]?.focus(); }
    else if (e.key === 'Home') { e.preventDefault(); list[0]?.focus(); }
    else if (e.key === 'End') { e.preventDefault(); list[list.length - 1]?.focus(); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); api.close(true); }
    else if (e.key === 'Tab') { api.close(false); }
  });
  wrap.append(btn, menu);
  return wrap;
}

document.addEventListener('click', (e) => {
  if (openMenu && !e.target.closest('.menu-wrap')) openMenu.close(false);
});

export function emptyNote(text, action) {
  return h('div', { class: 'empty-note' }, h('p', null, text), action || null);
}

export { clear, srOnly };
