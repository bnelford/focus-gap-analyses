/* Look up page: search, filter, sort, and compare the provider cards that
   scripts/build_pages.py writes into lookup.html. No dependencies, no requests.
   State lives in the URL, so a search or a comparison can be shared. */
(function () {
  'use strict';
  var MAX = 3;
  var form = document.getElementById('lk-form');
  var list = document.getElementById('lk-list');
  if (!form || !list) return;
  var $ = function (id) { return document.getElementById(id); };
  var cards = [].slice.call(list.children);
  var byId = {};
  cards.forEach(function (c, i) { c._order = i; byId[c.dataset.id] = c; });
  var dims = [].slice.call(form.querySelectorAll('[data-dim]'));
  var picked = [];

  // Lower case, no accents or punctuation. A term matches the start of any word, or
  // anywhere in the text once it has four letters, so "ai" is not found inside other
  // words but "newrelic" still finds New Relic.
  function squash(s) { return s.normalize('NFD').toLowerCase().replace(/[^a-z0-9]/g, ''); }
  cards.forEach(function (c) {
    c._words = c.dataset.search.split(/[^\p{L}\p{N}]+/u).map(squash);
    c._text = squash(c.dataset.search);
  });
  function matches(c, term) {
    return c._words.some(function (w) { return w.indexOf(term) === 0; }) || (term.length > 3 && c._text.indexOf(term) > -1);
  }

  function save() {
    var p = new URLSearchParams();
    [].forEach.call(form.elements, function (el) { if (el.name && el.value.trim()) p.set(el.name, el.value.trim()); });
    if (picked.length) p.set('compare', picked.join(','));
    var s = p.toString().replace(/%2C/g, ',');
    try { history.replaceState(null, '', (s ? '?' + s : location.pathname) + location.hash); } catch (e) { /* rate limited */ }
  }

  function filter() {
    var words = form.elements.q.value.split(/\s+/).map(squash).filter(Boolean);
    var status = form.elements.status.value;
    var category = form.elements.category.value;
    var shown = 0;
    cards.forEach(function (c) {
      var ok = words.every(function (w) { return matches(c, w); }) &&
        (!status || c.dataset.status === status) &&
        (!category || c.dataset.category === category) &&
        dims.every(function (d) { return !d.value || c.getAttribute('data-' + d.dataset.dim) === d.value; });
      c.hidden = !ok;
      if (ok) shown++;
    });
    $('lk-count').textContent = shown ? shown + ' of ' + cards.length + ' ratings' : 'No ratings match. Try a shorter name or reset the filters.';
    $('lk-reset').hidden = !(words.length || status || category || dims.some(function (d) { return d.value; }));
  }

  function sort() {
    var by = form.elements.sort.value;
    cards.slice().sort(function (a, b) {
      if (by === 'name') return a.dataset.name.localeCompare(b.dataset.name, 'en', { sensitivity: 'base' }) || a._order - b._order;
      if (by === 'run') return b.dataset.run.localeCompare(a.dataset.run) || a._order - b._order;
      return a._order - b._order;
    }).forEach(function (c) { list.appendChild(c); });
  }

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }

  // The jump button is only useful while the comparison is off screen.
  var inView = false;
  function showJump() { $('lk-jump').hidden = !picked.length || inView; }
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(function (es) { inView = es[es.length - 1].isIntersecting; showJump(); }).observe($('compare'));
  }

  function renderCompare() {
    var chosen = picked.map(function (id) { return byId[id]; });
    var full = picked.length >= MAX;
    cards.forEach(function (c) {
      var on = picked.indexOf(c.dataset.id) > -1;
      var btn = c.querySelector('.lk-pick');
      c.classList.toggle('is-picked', on);
      btn.setAttribute('aria-pressed', on);
      btn.textContent = on ? 'Comparing' : 'Compare';
      btn.disabled = full && !on;
    });
    $('compare').hidden = !chosen.length;
    showJump();
    $('lk-jump').textContent = 'Compare (' + chosen.length + ')';
    $('lk-hint').textContent = chosen.length < 2 ? 'Pick one or two more providers to compare.'
      : full ? 'Three is the most you can compare. Remove one to add another.' : 'You can add one more.';

    var table = $('lk-table');
    table.textContent = '';
    if (!chosen.length) return;
    var head = table.createTHead().insertRow();
    head.appendChild(el('th')).appendChild(el('span', 'Rating', 'bf-sr'));
    chosen.forEach(function (c) {
      var th = head.appendChild(el('th', c.dataset.name));
      th.scope = 'col';
      if (c.dataset.surface) th.appendChild(el('small', c.dataset.surface));
      var rm = th.appendChild(el('button', 'Remove', 'lk-remove'));
      rm.type = 'button';
      rm.dataset.remove = c.dataset.id;
      rm.setAttribute('aria-label', 'Remove ' + c.dataset.name + ' from comparison');
    });
    var body = table.createTBody();
    function row(label, fill) {
      var tr = body.insertRow();
      var th = tr.appendChild(el('th', label));
      th.scope = 'row';
      chosen.forEach(function (c) { fill(tr.insertCell(), c); });
    }
    row('Overall', function (td, c) { td.textContent = c.dataset.overall; td.className = 'bf-cell--' + c.dataset.variant; });
    dims.forEach(function (d) {
      row(d.dataset.label, function (td, c) {
        var v = c.getAttribute('data-' + d.dataset.dim);
        td.textContent = v;
        td.className = 'bf-cell--' + { Strong: 'ok', Partial: 'warn', Gap: 'bad' }[v];
      });
    });
    row('Analysis run', function (td, c) { td.textContent = c.querySelector('time').textContent; });
    row('Report', function (td, c) {
      var a = td.appendChild(el('a', 'Open'));
      a.href = c.querySelector('h2 a').getAttribute('href');
      a.setAttribute('aria-label', c.dataset.name + ' report');
    });
    if (chosen.some(function (c) { return c.dataset.docs; })) {
      row('FOCUS docs', function (td, c) {
        if (!c.dataset.docs) { td.textContent = 'None listed'; return; }
        var a = td.appendChild(el('a', 'Open'));
        a.href = c.dataset.docs;
        a.setAttribute('aria-label', c.dataset.name + ' FOCUS documentation');
      });
    }
  }

  function setPicked(next) { picked = next; renderCompare(); save(); }

  list.addEventListener('click', function (e) {
    var btn = e.target.closest('.lk-pick');
    if (!btn) return;
    var id = btn.closest('li').dataset.id;
    var on = picked.indexOf(id) > -1;
    // The comparison sits above the list, so hold the card still as it grows.
    var top = btn.getBoundingClientRect().top;
    setPicked(on ? picked.filter(function (x) { return x !== id; }) : picked.concat(id).slice(0, MAX));
    window.scrollBy({ top: btn.getBoundingClientRect().top - top, behavior: 'instant' });
  });
  $('compare').addEventListener('click', function (e) {
    var id = e.target.dataset.remove;
    if (!id && e.target.id !== 'lk-clear') return;
    setPicked(id ? picked.filter(function (x) { return x !== id; }) : []);
    (picked.length ? $('compare') : form.elements.q).focus({ preventScroll: true });
  });
  $('lk-jump').addEventListener('click', function () {
    $('compare').scrollIntoView();
    $('compare').focus({ preventScroll: true });
  });
  $('lk-reset').addEventListener('click', function () {
    var by = form.elements.sort.value;
    form.reset();
    form.elements.sort.value = by;
    filter(); save();
    form.elements.q.focus();
  });
  form.addEventListener('input', function (e) {
    if (e.target.name === 'sort') sort(); else filter();
    save();
  });
  form.addEventListener('submit', function (e) { e.preventDefault(); form.elements.q.blur(); });

  // Start from the URL. A select ignores a value it does not have.
  var params = new URLSearchParams(location.search);
  [].forEach.call(form.elements, function (f) {
    if (!f.name || !params.has(f.name)) return;
    f.value = params.get(f.name);
    if (f.selectedIndex === -1) f.value = '';
  });
  if (dims.some(function (d) { return d.value; })) form.querySelector('details').open = true;
  picked = (params.get('compare') || '').split(',').filter(function (id, i, all) {
    return Object.prototype.hasOwnProperty.call(byId, id) && all.indexOf(id) === i;
  }).slice(0, MAX);
  sort(); filter(); renderCompare();
})();
