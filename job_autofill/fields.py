"""Discover form fields, buttons and page state in every frame of a Playwright page."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Frame, Page

EXTRACT_JS = r"""
() => {
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const isVisible = el => {
    if (!el || !el.isConnected) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const shownViaLabel = el => {
    if (isVisible(el)) return true;
    return !!(el.labels && [...el.labels].some(isVisible)) || isVisible(el.parentElement);
  };
  // collect the document plus every open shadow root, so web-component forms are found too
  const roots = [];
  (function walk(root) { roots.push(root); for (const e of root.querySelectorAll('*')) if (e.shadowRoot) walk(e.shadowRoot); })(document);
  const deepAll = sel => roots.flatMap(r => [...r.querySelectorAll(sel)]);
  const up = n => n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
  window.__afN = window.__afN || 0;
  const idOf = el => {
    if (!el.dataset.afId) el.dataset.afId = 'af' + (++window.__afN);
    return el.dataset.afId;
  };
  const textByIds = (ids, ref) => clean(ids.split(/\s+/).map(i => {
    const root = ref && ref.getRootNode ? ref.getRootNode() : document;
    const e = (root.getElementById ? root.getElementById(i) : null) || document.getElementById(i);
    return e ? (e.innerText || e.textContent) : '';
  }).join(' '));
  const CONTROL = 'input,select,textarea,[contenteditable="true"],[role=combobox],canvas';
  const nearText = (el, maxUp = 4) => {
    let node = el;
    for (let i = 0; i < maxUp && node && node !== document.body; i++) {
      let prev = node.previousElementSibling;
      while (prev) {
        if (!prev.matches('script,style,button') && !prev.matches(CONTROL) && !prev.querySelector(CONTROL)) {
          const t = clean(prev.innerText);
          if (t && t.length < 400) return t;
        }
        if (prev.matches(CONTROL) || (prev.querySelector && prev.querySelector(CONTROL))) return '';
        prev = prev.previousElementSibling;
      }
      node = up(node);
    }
    return '';
  };
  const ownLabel = el => {
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = textByIds(lb, el); if (t) return t; }
    if (el.labels && el.labels.length) {
      const t = clean([...el.labels].map(l => l.innerText).join(' ')); if (t) return t;
    }
    const al = el.getAttribute('aria-label'); if (al) return clean(al);
    return '';
  };
  const contextOf = el => {
    let n = el.parentElement;
    for (let i = 0; i < 2 && n && n.parentElement && n.parentElement !== document.body; i++) n = n.parentElement;
    return n ? clean(n.innerText).slice(0, 250) : '';
  };
  // nearest section heading before the field ("Education", "Work experience") – tells rules which
  // "End date year" this is. Real headings first, then header-like elements (Greenhouse: <div class="education--header"><p>)
  const HEADING = 'h1,h2,h3,h4,h5,legend,[role=heading],[class*=section-title i],[class*=section__title i],[class*=sectionTitle]';
  const HEADERISH = '[class*=header i],[class*=heading i],[class*=title i]';
  const sectionOf = el => {
    let n = el.parentElement;
    for (let i = 0; i < 12 && n && n !== document.body; i++, n = n.parentElement) {
      for (const sel of [HEADING, HEADERISH]) {
        const hs = [...n.querySelectorAll(sel)].filter(h => !h.contains(el) &&
          (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) &&
          !h.querySelector('input,select,textarea,button') && clean(h.innerText).length > 1 && clean(h.innerText).length < 60);
        if (hs.length) return clean(hs[hs.length - 1].innerText).slice(0, 60);
      }
    }
    return '';
  };
  // class names / ids / automation ids of the field's containers ("education--container", "workExperience-2")
  const containerHints = el => {
    const out = [];
    let n = el.parentElement;
    for (let i = 0; i < 12 && n && n !== document.body; i++, n = n.parentElement) {
      const c = [typeof n.className === 'string' ? n.className : '', n.id || '', n.getAttribute('data-automation-id') || '',
                 n.getAttribute('data-testid') || ''].join(' ');
      if (c.trim()) out.push(c.replace(/remix-css-\S+|css-\S+/g, ''));
    }
    return out.join(' ').replace(/\s+/g, ' ').slice(0, 400);
  };
  const describedBy = el => {
    const d = el.getAttribute('aria-describedby'); return d ? textByIds(d, el).slice(0, 300) : '';
  };
  // Title of the field's own container (Ashby/Lever/Greenhouse style: <div><label>Question</label>...<input></div>).
  // Climbs while the container holds no other form controls, so it never reads a neighbour's label.
  const TITLE_SEL = 'label, legend, h1, h2, h3, h4, h5, h6, [class*=title i], [class*=question i], [class*=heading i]';
  const isOther = (c, allowed) => !allowed.has(c) && c.type !== 'hidden' && !(c.closest && c.closest('[aria-hidden=true]'))
    && (isVisible(c) || c.type === 'file' || c.type === 'radio' || c.type === 'checkbox');
  const ownTerritory = function* (el, allowed, maxUp = 5) {
    let node = up(el);
    for (let i = 0; i < maxUp && node && node !== document.body; i++) {
      if ([...node.querySelectorAll(CONTROL)].some(c => isOther(c, allowed))) return;
      yield node;
      node = up(node);
    }
  };
  const containerTitle = (el, allowed, skip = new Set()) => {
    for (const node of ownTerritory(el, allowed)) {
      for (const t of node.querySelectorAll(TITLE_SEL)) {
        if (skip.has(t) || t.querySelector(CONTROL) || !(t.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
        const txt = clean(t.innerText);
        if (txt && txt.length < 300) return txt;
      }
    }
    return '';
  };
  const contextLevels = (el, allowed) => [...ownTerritory(el, allowed)].map(n => clean(n.innerText).slice(0, 160)).filter(Boolean);
  const groupQuestion = els => {
    const first = els[0];
    const allowed = new Set(els);
    const optionLabels = new Set(els.flatMap(e => [...(e.labels || [])]));
    const fs = first.closest('fieldset');
    if (fs && els.every(e => fs.contains(e))) {
      const lg = fs.querySelector('legend'); if (lg && clean(lg.innerText)) return clean(lg.innerText);
    }
    const rg = first.closest('[role=radiogroup],[role=group]');
    if (rg && els.every(e => rg.contains(e))) {
      const lb = rg.getAttribute('aria-labelledby'); if (lb) { const t = textByIds(lb, rg); if (t) return t; }
      const al = rg.getAttribute('aria-label'); if (al) return clean(al);
    }
    const title = containerTitle(first, allowed, optionLabels);
    if (title) return title;
    let anc = first.parentElement;
    while (anc && !els.every(e => anc.contains(e))) anc = anc.parentElement;
    if (!anc) return '';
    for (const child of anc.children) {
      if (child.matches('input') || optionLabels.has(child) || els.some(e => child.contains(e))) continue;
      const t = clean(child.innerText); if (t && t.length < 400) return t;
    }
    return nearText(anc, 2);
  };
  // required: HTML attribute, aria, a '*' in the text, or a title styled as required (e.g. Ashby's class="..._required_...")
  // the group a control belongs to (<div role=group aria-labelledby=... aria-required=...>, <fieldset>)
  const groupOf = el => el.closest('[role=group][aria-labelledby], [role=group][aria-label], [role=radiogroup][aria-labelledby]');
  const groupLabel = el => {
    const g = groupOf(el);
    if (!g) return '';
    const lb = g.getAttribute('aria-labelledby');
    return lb ? textByIds(lb, g) : clean(g.getAttribute('aria-label'));
  };
  // a label that only names the button next to it ("Attach", "Upload", "Choose file") says nothing about the question
  const ACTION_ONLY = /^(attach|upload|browse|choose( a)? file|select( a)? file|add( a)? file|drop (a )?file( here)?|enter manually|dropbox|google drive)$/i;
  const required = (el, label, allowed) => {
    // '*' and its look-alikes (Lever uses '✱') mark required questions
    if (el.required || el.getAttribute('aria-required') === 'true' || /[*✱∗﹡＊⁎]\s*$|[*✱∗﹡＊⁎]\s*\(|\brequired\b|\(?(obligatorio|requerido|obligatoire|requis|erforderlich|pflichtfeld|obbligatorio|obrigatório|verplicht)\)?\s*$/i.test(label || '')) return true;
    const g = groupOf(el);
    if (g && g.getAttribute('aria-required') === 'true') return true;
    for (const node of ownTerritory(el, allowed || new Set([el]), 4))
      if (node.querySelector('label[class*=required i], legend[class*=required i], [class*=title i][class*=required i]')) return true;
    return false;
  };

  const fields = [];
  const doneGroups = new Set();  // elements already part of a reported group
  // Yes/No style button groups (e.g. Ashby): <button aria-pressed> options plus a hidden input holding the result
  const toggleBoxes = new Set();
  for (const btn of deepAll('button[aria-pressed], [role=button][aria-pressed]')) {
    const box = btn.parentElement;
    if (!box || toggleBoxes.has(box) || !isVisible(btn)) continue;
    const opts = [...box.querySelectorAll(':scope > button[aria-pressed], :scope > [role=button][aria-pressed]')].filter(isVisible);
    if (opts.length < 2 || opts.length > 8) continue;
    toggleBoxes.add(box);
    const all = new Set([...box.querySelectorAll('input, button')]);
    const label = containerTitle(box.querySelector('input') || opts[0], all) || nearText(box, 2);
    fields.push({ id: idOf(opts[0]), kind: 'toggle', label, type: 'toggle', name: '', html_id: '', placeholder: '', help: '',
      context: contextOf(box), required: required(opts[0], label, all),
      options: opts.map(o => ({ id: idOf(o), label: clean(o.innerText || o.getAttribute('aria-label')), value: o.dataset.option || '',
                                checked: o.getAttribute('aria-pressed') === 'true' })),
      value: opts.filter(o => o.getAttribute('aria-pressed') === 'true').map(o => clean(o.innerText)) });
  }
  const els = deepAll('input, select, textarea, [contenteditable="true"], [role="textbox"], [role="combobox"], button[aria-haspopup="listbox"], canvas');
  for (const el of els) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : tag)).toLowerCase();
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    if (tag === 'input' && ['hidden', 'submit', 'button', 'reset', 'image', 'password', 'search'].includes(type)) continue;
    // site furniture, not the application: header/nav/footer bars, search, language pickers, cookie & newsletter boxes
    if (el.closest('[role=search], nav, footer, header, [role=banner], [role=navigation], [role=contentinfo], ' +
                   '[data-automation-id*=utility i], [data-automation-id=header i], [class*=language-select i], ' +
                   '[class*=lang-switch i], [id*=cookie i], [class*=cookie i], [id*=consent-banner i], [class*=newsletter i]')
        && !el.closest('form[id*=appl i], form[class*=appl i], [role=main] form')) continue;
    const base = {
      name: el.getAttribute('name') || '', html_id: el.id || '', autocomplete: el.getAttribute('autocomplete') || '',
      placeholder: el.getAttribute('placeholder') || '', type, help: describedBy(el), section: sectionOf(el), containers: containerHints(el),
    };

    if (tag === 'input' && type === 'file') {
      // file inputs are often invisible; only require that their container is rendered (not a hidden step)
      if (!(el.getClientRects().length || (el.parentElement && el.parentElement.getClientRects().length))) continue;
      const own = new Set([el]);
      let label = ownLabel(el);
      if (!label || ACTION_ONLY.test(label)) label = groupLabel(el) || containerTitle(el, own) || nearText(el, 2) || label;
      fields.push({ ...base, id: idOf(el), kind: 'file', label, context: contextOf(el), contexts: contextLevels(el, own),
        accept: el.getAttribute('accept') || '', multiple: el.multiple, required: required(el, label),
        value: el.files && el.files.length ? el.files[0].name : '' });
      continue;
    }
    if (tag === 'input' && (type === 'radio' || type === 'checkbox')) {
      if (el.parentElement && toggleBoxes.has(el.parentElement)) continue;   // stores a Yes/No button choice
      if (!shownViaLabel(el)) continue;
      const nm = el.name;
      const form = el.form || el.getRootNode() || document;
      let group = nm ? [...form.querySelectorAll(`input[type=${type}][name="${CSS.escape(nm)}"]`)].filter(shownViaLabel) : [el];
      // Some forms (e.g. Ashby) give every checkbox its own name: group them by their fieldset / group instead
      const box = el.closest('fieldset, [role=group], [role=radiogroup]');
      if (group.length === 1 && box) {
        const inBox = [...box.querySelectorAll(`input[type=${type}]`)].filter(shownViaLabel);
        if (inBox.length > 1) group = inBox;
      }
      if (group.some(g => doneGroups.has(g))) continue;
      group.forEach(g => doneGroups.add(g));
      const options = group.map(r => ({ id: idOf(r), label: ownLabel(r) || r.value, value: r.value, checked: r.checked }));
      if (type === 'checkbox' && group.length === 1) {
        const label = ownLabel(el) || nearText(el);
        const fs = el.closest('fieldset'); const lg = fs && fs.querySelector('legend');
        const q = (lg ? clean(lg.innerText) : '') || containerTitle(el, new Set([el]), new Set(el.labels || []))
                  || (fs ? clean(fs.innerText).slice(0, 300) : '');
        fields.push({ ...base, id: idOf(el), kind: 'checkbox', label, question: q && q !== label ? q : '',
          context: contextOf(el), required: required(el, label), value: el.checked, options });
      } else {
        const label = groupQuestion(group);
        fields.push({ ...base, id: idOf(el), kind: type === 'radio' ? 'radio' : 'checkbox_group', label,
          context: contextOf(el), required: group.some(g => g.required) || required(el, label, new Set(group)),
          value: options.filter(o => o.checked).map(o => o.label), options });
      }
      continue;
    }
    if (!isVisible(el)) continue;
    // hidden helper inputs (e.g. React-Select's "required" shim) are not questions
    if (el.getAttribute('aria-hidden') === 'true' || (el.closest('[aria-hidden=true]') && tag !== 'canvas')) continue;
    if (el.tabIndex === -1 && tag === 'input' && !ownLabel(el) && !el.getAttribute('placeholder')) continue;
    if (/iti__search|iti__country/.test(el.className || '')) continue;   // phone-number widget's own country search
    if (tag === 'canvas') {
      const hay = (el.id + ' ' + el.className + ' ' + nearText(el) + ' ' + contextOf(el)).toLowerCase();
      if (!/sign/.test(hay)) continue;
      const r = el.getBoundingClientRect();
      fields.push({ ...base, id: idOf(el), kind: 'signature', label: nearText(el) || 'Signature',
        context: contextOf(el), required: /\*/.test(nearText(el)), value: '', width: r.width, height: r.height });
      continue;
    }
    const near = nearText(el, 2);
    const label = ownLabel(el) || containerTitle(el, new Set([el])) || near || clean(el.getAttribute('placeholder')) || clean(el.getAttribute('title')) || nearText(el, 4) || el.name || el.id || '';
    if (near && near !== label && !base.help) base.help = near.slice(0, 300);
    if (tag === 'select') {
      const options = [...el.options].filter(o => !o.disabled).map(o => ({ label: clean(o.text), value: o.value }));
      const sel = el.selectedOptions && el.selectedOptions[0];
      fields.push({ ...base, id: idOf(el), kind: 'select', label, context: contextOf(el), required: required(el, label),
        multiple: el.multiple, options, value: sel ? clean(sel.text) : '' });
      continue;
    }
    const role = el.getAttribute('role');
    if (role === 'combobox' || el.getAttribute('aria-autocomplete') === 'list' || (tag === 'button' && el.getAttribute('aria-haspopup') === 'listbox')) {
      // custom dropdowns often show the chosen value in a sibling element, not in the input itself
      let shown = clean(el.value !== undefined ? el.value : el.innerText);
      let multi = el.getAttribute('aria-multiselectable') === 'true';
      for (const node of ownTerritory(el, new Set([el]), 4)) {
        const vals = [...node.querySelectorAll('[class*=single-value], [class*=multi-value__label], [class*=multiValue] [class*=label], [class*=selected-value]')].map(v => clean(v.innerText)).filter(Boolean);
        if (node.querySelector('[class*=is-multi], [class*=--multi]')) multi = true;
        if (vals.length && !shown) shown = vals.join(', ');
        if (vals.length) break;
      }
      fields.push({ ...base, id: idOf(el), kind: 'combobox', label, context: contextOf(el), required: required(el, label),
        value: shown, multiple: multi, is_button: tag !== 'input', controls: el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || '' });
      continue;
    }
    if (tag === 'textarea' || el.isContentEditable || role === 'textbox') {
      fields.push({ ...base, id: idOf(el), kind: tag === 'textarea' ? 'textarea' : 'richtext', label, context: contextOf(el),
        required: required(el, label), maxlength: el.maxLength > 0 ? el.maxLength : null,
        value: tag === 'textarea' ? el.value : clean(el.innerText) });
      continue;
    }
    if (tag === 'input') {
      fields.push({ ...base, id: idOf(el), kind: 'text', label, context: contextOf(el), required: required(el, label),
        maxlength: el.maxLength > 0 ? el.maxLength : null, value: el.value });
    }
  }

  const buttons = deepAll('button, input[type=submit], input[type=button], a, [role=button]')
    .filter(b => !b.hasAttribute('aria-pressed'))
    .filter(isVisible)
    .map(b => ({ id: idOf(b), text: clean(b.innerText || b.value || b.getAttribute('aria-label') || '').slice(0, 80),
      tag: b.tagName.toLowerCase(), type: (b.getAttribute('type') || '').toLowerCase(),
      disabled: !!b.disabled || b.getAttribute('aria-disabled') === 'true' }))
    .filter(b => b.text && b.text.length <= 60);

  const errors = deepAll('[role=alert], .error, .errors, .invalid-feedback, .field-error, [class*="error-message"], [class*="errorMessage"], [aria-live=assertive]')
    .filter(isVisible).map(e => clean(e.innerText)).filter(t => t && t.length < 300);
  // error banners without role=alert (e.g. Ashby's 'Your form needs corrections'): smallest elements whose text says so
  const ERR = /needs? corrections?|missing (entry|entries|information)|\b(is|are) required\b|please (fix|correct|complete)|there (was|were) (an |some )?(errors?|problems?)|could not be submitted|es obligatorio|campo obligatorio|no es válido|est obligatoire|champ obligatoire|ist erforderlich|ungültig|è obbligatorio|é obrigatório|is verplicht|ongeldig/i;
  for (const el of deepAll('li, p, span, div')) {
    const t = clean(el.innerText);
    if (!t || t.length > 250 || !ERR.test(t) || !isVisible(el)) continue;
    if ([...el.children].some(c => ERR.test(clean(c.innerText)))) continue;   // keep the most specific element
    if (!errors.includes(t)) errors.push(t);
  }
  const invalid = deepAll('[aria-invalid=true]').map(e => e.dataset.afId).filter(Boolean);

  // ---- per-field validity and field-level error messages (what exactly is wrong, and where)
  const byAfId = id => deepAll(`[data-af-id="${id}"]`)[0];
  const ERRWORD = /error|invalid|required|must|please|enter a valid|not (a )?valid|incorrect|too (short|long)|format|missing|obligatori|requerido|obligatoire|erforderlich|pflicht|obbligatori|obrigatóri|verplicht|inválid|invalide|ungültig|non valido|ongeldig|fehler|erreur|errore|erro\b|fout/i;
  for (const f of fields) {
    const el = byAfId(f.id);
    if (!el) continue;
    const group = new Set([el, ...(f.options || []).map(o => o.id && byAfId(o.id)).filter(Boolean)]);
    if (el.validity && !['combobox', 'toggle'].includes(f.kind)) {
      f.valid = el.validity.valid;
      if (!el.validity.valid) f.validation = el.validationMessage || '';
    }
    for (const a of ['pattern', 'inputmode', 'min', 'max', 'minlength', 'step']) {
      const v = el.getAttribute(a); if (v) f[a] = v;
    }
    f.aria_invalid = el.getAttribute('aria-invalid') === 'true';
    let msg = '';
    const em = el.getAttribute('aria-errormessage'); if (em) msg = textByIds(em, el);
    if (!msg) { const d = describedBy(el); if (d && ERRWORD.test(d)) msg = d; }
    if (!msg) {
      for (const node of ownTerritory(el, group, 3)) {
        const cand = [...node.querySelectorAll('[class*=error i], [class*=invalid i], [role=alert], [class*=danger i], [class*=warning i]')]
          .filter(e => !e.matches('input,select,textarea') && isVisible(e) && clean(e.innerText) && clean(e.innerText).length < 250);
        if (cand.length) { msg = clean(cand[cand.length - 1].innerText); break; }
      }
    }
    if (msg) f.error = msg.slice(0, 250);
    if (f.kind === 'file') {
      // upload widgets usually show the chosen file's name near the input
      const near = [...ownTerritory(el, group, 3)].map(n => clean(n.innerText)).join(' ');
      const m = near.match(/[\w().\- ]{1,80}\.(pdf|docx?|odt|rtf|txt|png|jpe?g)\b/i);
      if (m) f.shown_file = m[0].trim();
      f.files = el.files ? el.files.length : 0;
    }
  }

  // ---- overlays: cookie banners, pop-ups and modal dialogs (and whether they block the form)
  const overlays = [];
  const OVL = '[role=dialog], [role=alertdialog], [aria-modal=true], dialog[open], [id*=cookie i], [class*=cookie i], ' +
              '[id*=consent i], [class*=consent-banner i], [id*=onetrust i], [class*=onetrust i], [id*=cookiebot i], ' +
              '[class*=modal i], [class*=popup i], [class*=lightbox i], [class*=interstitial i]';
  const fieldEls = new Set(fields.map(f => byAfId(f.id)).filter(Boolean));
  for (const o of deepAll(OVL)) {
    if (!isVisible(o)) continue;
    const r = o.getBoundingClientRect();
    if (r.width * r.height < 12000) continue;
    if (overlays.some(x => x._el.contains(o))) continue;
    const st = getComputedStyle(o);
    const floating = ['fixed', 'sticky', 'absolute'].includes(st.position) || o.matches('dialog, [aria-modal=true], [role=dialog]');
    if (!floating) continue;
    const text = clean(o.innerText).slice(0, 300);
    if (!text) continue;
    const hasForm = [...fieldEls].some(e => o.contains(e)) && [...fieldEls].filter(e => o.contains(e)).length >= 2;
    const kind = /cookie|consent|we use (cookies|technologies)|privacy (settings|preferences)|gdpr/i.test(text) ? 'cookie' : 'modal';
    const btns = [...o.querySelectorAll('button, [role=button], a, input[type=button], input[type=submit]')]
      .filter(isVisible).map(b => ({ id: idOf(b), text: clean(b.innerText || b.value || b.getAttribute('aria-label') || b.title || '').slice(0, 60) }))
      .filter(b => b.text || true).slice(0, 15);
    overlays.push({ _el: o, id: idOf(o), kind, text, buttons: btns, has_form: hasForm });
  }
  // does an overlay cover the fields? (what would actually receive a click)
  const visibleFields = [...fieldEls].filter(isVisible).slice(0, 8);
  for (const ov of overlays) {
    ov.blocking = visibleFields.some(e => {
      const r = e.getBoundingClientRect();
      const x = r.left + Math.min(r.width / 2, 20), y = r.top + r.height / 2;
      if (y < 0 || y > innerHeight) return false;
      const top = document.elementFromPoint(x, y);
      return top && ov._el.contains(top) && !ov._el.contains(e);
    }) || (ov.kind === 'modal' && !ov.has_form && visibleFields.length > 0 && ov._el.matches('[aria-modal=true], dialog[open]'));
  }
  overlays.forEach(o => delete o._el);

  const captcha = [...document.querySelectorAll('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare"], iframe[title*="captcha" i]')]
    .some(f => isVisible(f) && !f.closest('.grecaptcha-badge'));
  const hasPassword = deepAll('input[type=password]').some(isVisible);
  const markers = [...document.querySelectorAll('iframe[src], script[src]')].map(e => e.src).join(' ').slice(0, 4000);
  const text = clean((document.body ? document.body.innerText : '') + ' ' + roots.slice(1).map(r => [...r.children].map(c => c.innerText || '').join(' ')).join(' '));
  return { fields, buttons, errors: [...new Set(errors)].slice(0, 20), invalid, captcha, hasPassword,
           title: document.title, text: text.slice(0, 12000), markers, shadowRoots: roots.length - 1, overlays,
           readyState: document.readyState, lang: (document.documentElement.lang || '').toLowerCase() };
}
"""


@dataclass
class Field:
    id: str
    kind: str  # text | textarea | richtext | select | radio | toggle | checkbox | checkbox_group | file | combobox | signature
    label: str
    frame: Frame
    raw: dict = field(default_factory=dict)

    # convenient accessors -------------------------------------------------
    @property
    def options(self) -> list[dict]:
        return self.raw.get("options") or []

    @property
    def required(self) -> bool:
        return bool(self.raw.get("required"))

    @property
    def value(self) -> Any:
        return self.raw.get("value")

    @property
    def input_type(self) -> str:
        return self.raw.get("type", "")

    @property
    def question(self) -> str:
        """The best human-readable question text for this field."""
        q = self.raw.get("question")
        return f"{q} — {self.label}" if q else self.label

    @property
    def haystack(self) -> str:
        r = self.raw
        return " ".join(str(x) for x in (self.label, r.get("question", ""), r.get("name", ""),
                                         r.get("html_id", ""), r.get("placeholder", ""),
                                         r.get("autocomplete", "")))

    @property
    def dom_id(self) -> str:
        return self.raw["id"]

    def locator(self, option_id: str | None = None):
        return self.frame.locator(f'[data-af-id="{option_id or self.dom_id}"]')

    def describe(self) -> dict:
        """Compact JSON-able description for the LLM."""
        r = self.raw
        d = {"id": self.id, "kind": self.kind, "question": self.question, "required": self.required}
        if self.input_type not in ("text", self.kind):
            d["input_type"] = self.input_type
        for k in ("placeholder", "help", "maxlength", "accept"):
            if r.get(k):
                d[k] = r[k]
        if self.options:
            d["options"] = [o["label"] for o in self.options]
        if r.get("context") and r.get("context") != self.label:
            d["context"] = r["context"][:200]
        return d

    def is_empty(self) -> bool:
        from .textmatch import is_placeholder
        v = self.value
        if self.kind in ("radio", "checkbox_group", "toggle"):
            return not v
        if self.kind == "checkbox":
            return not v
        if self.kind == "select":
            return not v or is_placeholder(v)
        return not str(v or "").strip()


@dataclass
class Button:
    id: str
    text: str
    frame: Frame
    disabled: bool = False
    tag: str = ""
    type: str = ""
    dom_id: str = ""

    def locator(self):
        return self.frame.locator(f'[data-af-id="{self.dom_id or self.id}"]')


@dataclass
class PageSnapshot:
    fields: list[Field]
    buttons: list[Button]
    errors: list[str]
    invalid_ids: set[str]
    captcha: bool
    has_password: bool
    title: str
    text: str
    markers: str = ""
    url: str = ""
    overlays: list = field(default_factory=list)   # [{id, kind: cookie|modal, text, buttons, has_form, blocking, frame}]
    lang: str = "en"                                # the form's language (i18n.detect_language)

    @property
    def signature(self) -> tuple:
        """Identifies 'the same form step' across re-extractions."""
        return tuple(sorted((f.kind, f.label[:60]) for f in self.fields))


LANGUAGE_NAMES = {
    "english", "español", "espanol", "français", "francais", "deutsch", "italiano", "português", "portugues",
    "nederlands", "polski", "svenska", "dansk", "norsk", "suomi", "magyar", "română", "romana", "türkçe", "turkce",
    "čeština", "cestina", "ελληνικά", "русский", "українська", "日本語", "中文", "简体中文", "繁體中文", "한국어",
    "العربية", "עברית", "हिन्दी", "bahasa indonesia", "bahasa melayu", "tiếng việt", "ไทย", "català", "hrvatski",
}


def is_site_language_picker(f: "Field") -> bool:
    """The site's display-language menu (not 'Which languages do you speak?'): most options are language names
    written in their own language, and the label is a widget name or mentions the site language."""
    labels = [o.get("label", "") for o in f.options]
    if len(labels) < 4:
        return False
    named = sum(1 for lb in labels if re.sub(r"\s*\(.*?\)\s*", "", lb.replace("\u200f", "")).strip().lower() in LANGUAGE_NAMES)
    if named < 0.6 * len(labels):
        return False
    lab = f.label.strip()
    widgetish = bool(re.fullmatch(r"[a-z]+(?:[A-Z][a-z0-9]*)+|[a-z0-9_\-]+", lab))     # languageSelectorButton
    return widgetish or bool(re.search(r"\b(site |display |page )?language\b|\blang\b", lab, re.I)) and \
        not re.search(r"\b(speak|fluent|proficien|native|spoken|written)\b", lab, re.I)


async def snapshot(page: Page) -> PageSnapshot:
    """Extract fields/buttons from the main frame and every child frame (e.g. embedded ATS iframes)."""
    fields, buttons, errors, invalid = [], [], [], set()
    captcha = has_pw = False
    title, text, markers = "", "", ""
    overlays: list = []
    declared = ""
    for idx, frame in enumerate(page.frames):
        prefix = f"f{idx}-" if idx else ""
        try:
            data = await frame.evaluate(EXTRACT_JS)
        except Exception:
            continue  # detached / cross-origin frame that is not ready
        markers += " " + data.get("markers", "")
        for o in data.get("overlays", []):
            o["frame"] = frame
            o["uid"] = prefix + o["id"]
            overlays.append(o)
        if frame == page.main_frame:
            title, text = data["title"], data["text"]
            declared = declared or data.get("lang", "")
        elif data["fields"]:
            text = text + "\n" + data["text"][:6000]
            declared = data.get("lang", "") or declared       # the form's own frame says best
        new = [Field(id=prefix + f["id"], kind=f["kind"], label=f.get("label", ""), frame=frame, raw=f)
               for f in data["fields"]]
        fields += [f for f in new if not is_site_language_picker(f)]
        buttons += [Button(id=prefix + b["id"], text=b["text"], frame=frame, disabled=b["disabled"],
                           tag=b["tag"], type=b["type"], dom_id=b["id"]) for b in data["buttons"]]
        errors += data["errors"]
        invalid |= {prefix + i for i in data["invalid"]}
        captcha |= data["captcha"]
        has_pw |= data["hasPassword"]
    for prev, f in zip([None] + fields[:-1], fields):
        f.raw["prev_label"] = prev.question if prev is not None and prev.frame == f.frame else ""
    from .i18n import detect_language
    form_text = " ".join(f.question for f in fields) + " " + text[:4000]
    return PageSnapshot(fields, buttons, errors, invalid, captcha, has_pw, title, text,
                        markers=markers + " " + " ".join(f.url for f in page.frames), url=page.url,
                        overlays=overlays, lang=detect_language(declared, form_text))
