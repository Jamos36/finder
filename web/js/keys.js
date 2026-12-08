// Global keyboard shortcuts (UX_SPEC section 8). One handler on document.
import { moveSelection, focusSearch, runAction, toggleThread } from './review.js';
import { shortcutsDialog, dialogOpen } from './dialogs.js';
import { closeMenus } from './ui.js';

let gPending = 0;

function typing(target) {
  if (!target || !target.closest) return false;
  return !!target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]');
}

export function initKeys({ go, currentPage }) {
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    if (dialogOpen()) return; // dialogs handle their own keys
    if (e.key === 'Escape') { closeMenus(); return; }
    if (typing(e.target)) return;
    const k = (e.key || '').toLowerCase();

    if (gPending && Date.now() - gPending < 1500) {
      gPending = 0;
      const dest = { q: '#/review', d: '#/data', r: '#/rules' }[k];
      if (dest) { e.preventDefault(); go(dest); }
      return;
    }
    gPending = 0;

    if (k === 'g') { gPending = Date.now(); return; }
    if (e.key === '?') { e.preventDefault(); shortcutsDialog(); return; }
    if (currentPage() !== 'review') return;

    const trigger = (name) => {
      const btn = document.querySelector(`.action-bar [data-action="${name}"]`);
      if (runAction(name, btn || undefined)) e.preventDefault();
    };
    switch (k) {
      case 'j': e.preventDefault(); moveSelection(1); break;
      case 'k': e.preventDefault(); moveSelection(-1); break;
      case '/': e.preventDefault(); focusSearch(); break;
      case 'a': trigger('assign'); break;
      case 'd': trigger('decide'); break;
      case 'c': trigger('context'); break;
      case 'e': trigger('escalate'); break;
      case 'r': trigger('reopen'); break;
      case 't': if (document.getElementById('full-btn')) { e.preventDefault(); toggleThread(); } break;
      default: break;
    }
  });
}
