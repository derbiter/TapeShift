'use strict';
(function () {
  const byId = id => document.getElementById(id);
  const all = (selector, scope = document) => Array.from(scope.querySelectorAll(selector));
  const search = byId('search'), warnings = byId('warnings');

  function filter() {
    const term = search.value.trim().toLowerCase();
    for (const row of all('tbody tr, .entry')) {
      row.hidden = !row.textContent.toLowerCase().includes(term) ||
        !!(warnings && warnings.checked && row.closest('#finder') && !row.classList.contains('warning'));
    }
  }
  search.oninput = filter;
  if (warnings) warnings.onchange = filter;
  for (const table of all('table')) {
    all('th', table).forEach((th, i) => {
      const button = document.createElement('button');
      button.textContent = th.textContent + ' ↕';
      th.textContent = '';
      th.appendChild(button);
      let dir = 1;
      button.onclick = () => {
        const body = table.tBodies[0];
        Array.from(body.rows).sort((a, b) => dir * a.cells[i].textContent.localeCompare(
          b.cells[i].textContent, undefined, {numeric: true})).forEach(row => body.appendChild(row));
        dir *= -1;
      };
    });
  }
  all('a[href^="#"]').forEach(link => link.onclick = () => {
    const target = byId(link.hash.slice(1));
    if (!target) return;
    byId('technical').open = target !== byId('review');
    if (target.matches('details')) target.open = true;
    if (target.hidden) {
      search.value = '';
      filter();
    }
    setTimeout(() => target.scrollIntoView({block: 'start'}), 0);
  });

  const cards = all('.question');
  if (!cards.length) return;
  const playback = makePlayer();
  const digest = document.querySelector('meta[name="tapeshift-report"]').content;
  const ids = cards.map(c => c.dataset.key);
  const key = 'TapeShift/1/' + digest;
  const hint = byId('status'), jump = byId('jump');
  const states = {pending:'Pending', agree:'Agreed', disagree:'Disagreed', later:'Later'};
  const valid = list => Array.isArray(list) && list.length === cards.length &&
    list.every(v => typeof v === 'string' && Object.prototype.hasOwnProperty.call(states,v));
  const matches = data => data && data.schema === 'tapeshift.review/1' && data.report === digest &&
    JSON.stringify(ids) === JSON.stringify(data.keys) && valid(data.choices);
  let votes = cards.map(() => 'pending'), current = 0;
  const history = [];
  function state() {
    return {schema:'tapeshift.review/1', report:digest, keys:ids, choices:votes};
  }
  function persist() {
    try {
      localStorage.setItem(key,JSON.stringify(state()));
      hint.textContent = 'Saved in this browser. Save a file for a portable copy.';
    } catch (_) {
      hint.textContent = 'Browser storage is off. Save your review before closing.';
    }
  }
  try {
    const old = JSON.parse(localStorage.getItem(key));
    if (matches(old)) {
      votes = old.choices;
      hint.textContent = 'Restored your decisions in this browser.';
    }
  } catch (_) {
    hint.textContent = 'Save your review before closing.';
  }

  function nextOpen(i) {
    for (let n=1; n<=cards.length; n++) {
      const j = (i+n) % cards.length;
      if (votes[j] === 'pending') return j;
    }
    return cards.length;
  }
  const locations = card => all('.location',card).map(el => el.textContent);
  const suggestion = card => card.querySelector('.suggestion').textContent;
  const needsCheck = i => votes[i] === 'later' || votes[i] === 'disagree';
  function checklist() {
    const list = byId('checklist');
    list.textContent = '';
    cards.forEach((card,i) => {
      const row = document.createElement('li'), button = document.createElement('button');
      button.textContent = (i+1) + ' · ' + states[votes[i]] + ' · ' + suggestion(card);
      button.onclick = () => show(i);
      row.appendChild(button);
      if (needsCheck(i)) row.className = 'issue';
      for (const file of all('.file',card)) {
        const path = document.createElement('code');
        path.className = 'location';
        path.textContent = file.querySelector('b').textContent + ' — ' + file.querySelector('.location').textContent;
        row.appendChild(path);
      }
      list.appendChild(row);
    });
  }
  cards.forEach((card,i) => {
    jump.add(new Option('',String(i)));
    for (const button of all('.copy',card)) {
      button.onclick = async () => {
        const path = button.closest('.file').querySelector('.location');
        try {
          await navigator.clipboard.writeText(path.textContent);
          button.textContent = 'Copied';
        } catch (_) {
          const range = document.createRange(), selection = window.getSelection();
          range.selectNodeContents(path);
          selection.removeAllRanges();
          selection.addRange(range);
          button.textContent = 'Selected · copy now';
        }
        setTimeout(() => {button.textContent = 'Copy path';}, 2500);
      };
    }
  });

  function show(i, navigate = true) {
    current = i;
    const finish = i === cards.length;
    cards.forEach((card,k) => {
      card.hidden = i !== k;
      jump.options[k].textContent = (k+1) + ' · ' + card.querySelector('.category').textContent + ' · ' + states[votes[k]];
    });
    const count = value => votes.filter(v => v === value).length;
    const done = count('agree') + count('disagree');
    byId('bar').value = done;
    byId('progress').textContent = done + ' of ' + cards.length + ' decided' + (count('later') ? ' · ' + count('later') + ' later' : '');
    playback(cards[i]);
    byId('finish').hidden = !finish;
    byId('choices').hidden = finish;
    byId('undo').disabled = !history.length;
    byId('prev').disabled = i === 0;
    byId('next').disabled = finish || (i === cards.length-1 && nextOpen(i) === i);
    byId('next').textContent = i === cards.length-1 && !count('pending') ? 'Summary ›' : 'Next ›';
    jump.selectedIndex = finish ? -1 : i;
    jump.hidden = finish;
    document.querySelector('.votes').hidden = finish;
    if (finish) {
      const more = count('pending') || votes.some((_,k) => needsCheck(k));
      byId('checklist').closest('details').open = true;
      byId('finish').querySelector('h2').textContent = more ? 'Some items need another look.' : 'You’ve reviewed every suggestion.';
      byId('results').textContent = count('agree')+' agreed · '+count('disagree')+' disagreed · '+
        count('later')+' for later · '+count('pending')+' pending.';
      const flagged = cards.filter((c,k) => c.classList.contains('kind-copy') && votes[k] === 'agree').length;
      byId('followup').textContent = (more ? 'Keep disputed and deferred recordings until you check them. ' : '') +
        (flagged ? 'You flagged ' + flagged + (flagged === 1 ? ' export' : ' exports') +
          '. Verify backups and editing project links before considering any cleanup. ' : 'Keep all recordings. ') +
        'Choose Save review to download your decisions.';
      byId('again').textContent = more ? 'Revisit open questions' : 'Review choices';
      checklist();
    } else {
      const label = suggestion(cards[i]);
      byId('advice').textContent = 'Suggestion · '+label;
      byId('agree').setAttribute('aria-label','Agree · '+label);
      for (const action of ['agree','disagree','later'])
        byId(action).setAttribute('aria-pressed', String(votes[i] === action));
    }
    if (navigate) {
      const target = finish ? byId('finish') : cards[i].querySelector('h2');
      target.tabIndex = -1;
      target.focus({preventScroll:true});
      if (target.getBoundingClientRect().top < 0 || window.scrollY > 60) window.scrollTo(0,0);
    }
  }
  for (const action of ['agree','disagree','later']) {
    byId(action).onclick = () => {
      if (current >= votes.length) return;
      history.push([current,votes[current]]);
      votes[current] = action;
      persist();
      show(nextOpen(current));
    };
  }
  byId('prev').onclick = () => show(current-1);
  byId('next').onclick = () => show(current+1 === cards.length ? nextOpen(current) : current+1);
  byId('choices').onclick = () => show(cards.length);
  byId('again').onclick = () => show(Math.max(0,votes.findIndex((vote,i) => vote === 'pending' || needsCheck(i))));
  jump.onchange = () => show(jump.selectedIndex);
  byId('undo').onclick = () => {
    if (!history.length) return;
    const [i,old] = history.pop();
    current = i;
    if (Array.isArray(old)) votes = old;
    else votes[current] = old;
    persist();
    show(current);
  };
  byId('save').onclick = () => {
    const data = state();
    data.decisions = cards.map((card,i) => ({
      files:locations(card), suggestion:suggestion(card), decision:votes[i],
      roles:all('.file b',card).map(b => b.textContent),
      title:card.querySelector('h2').textContent,
      reason:card.querySelector('.why').textContent,
      notes:all('.file small',card).map(el => el.textContent)
    }));
    data.notice = 'Review notes only. No changes to recordings or tags. No approval for deletion.';
    const url = URL.createObjectURL(new Blob([JSON.stringify(data,null,2)], {type:'application/json'}));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'TapeShift-review-' + digest.slice(0,10) + '.json';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url),30000);
    hint.textContent = 'Check your downloads. This file contains private paths.';
  };
  byId('load').onclick = () => byId('file').click();
  byId('file').onchange = async event => {
    const file = event.target.files[0];
    if (!file) return;
    event.target.value = '';
    try {
      if (file.size > 16 * 1024 * 1024) throw Error();
      const data = JSON.parse(await file.text());
      if (!matches(data)) throw Error();
      history.push([current,votes.slice()]);
      votes = data.choices;
      persist();
      show(nextOpen(-1));
      hint.textContent = 'Review loaded. Undo restores the previous choices.';
    } catch (_) {
      hint.textContent = 'Choose a saved review for this exact scan. No choices changed.';
    }
  };

  // Only compare displayed JPEGs. This overlay never feeds back into verification.
  function overlay(pair, note) {
    const images = all('img',pair);
    const w = images[0].naturalWidth, h = images[0].naturalHeight;
    if (!w || !h || w !== images[1].naturalWidth || h !== images[1].naturalHeight) {
      note.textContent = 'Matching image sizes are needed. Check both frames directly.';
      return false;
    }
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    const [a,b] = images.map(image => {
      ctx.drawImage(image,0,0);
      return ctx.getImageData(0,0,w,h);
    });
    let marked = 0;
    for (let i=0; i<a.data.length; i+=4) {
      const diff = Math.max(Math.abs(a.data[i]-b.data[i]), Math.abs(a.data[i+1]-b.data[i+1]),
                            Math.abs(a.data[i+2]-b.data[i+2]));
      if (diff < 24) {
        const luma = (b.data[i]+b.data[i+1]+b.data[i+2])/5;
        b.data.fill(luma,i,i+3);
      } else {
        marked++;
        b.data.set([255,93,60],i);
      }
    }
    ctx.putImageData(b,0,0);
    images[1].parentElement.appendChild(canvas);
    note.textContent = marked ? 'Orange shows changed pixels in preview B. Compression can also cause changes.' :
      'No strong changes at preview size. Small differences can still exist in the originals.';
    return true;
  }
  for (const group of all('div.compare')) {
    const samples = all('.sample',group), highlight = group.querySelector('.highlight');
    const enlarge = group.querySelector('.enlarge'), note = group.querySelector('.explain');
    let index = 0;
    function clear() {
      all('canvas',group).forEach(c => c.remove());
      highlight.setAttribute('aria-pressed','false');
      note.textContent = '';
    }
    function sample(k) {
      clear();
      index = k;
      samples.forEach((s,i) => {s.hidden = i !== k;});
      highlight.hidden = all('img',samples[k]).length !== 2;
      enlarge.hidden = !samples[k].querySelector('img');
      if (samples.length > 1) {
        group.querySelector('.frame-count').textContent = (k+1)+' / '+samples.length;
        group.querySelector('.back-frame').disabled = k === 0;
        group.querySelector('.next-frame').disabled = k === samples.length-1;
      }
    }
    if (samples.length>1) {
      group.querySelector('.back-frame').onclick = () => sample(index-1);
      group.querySelector('.next-frame').onclick = () => sample(index+1);
    }
    highlight.onclick = () => {
      if (group.querySelector('canvas')) return clear();
      try {
        if (overlay(samples[index],note)) highlight.setAttribute('aria-pressed','true');
      } catch (_) {note.textContent = 'Overlay unavailable. Compare the original recordings.';}
    };
    enlarge.onclick = () => {
      const large = group.classList.toggle('large');
      enlarge.setAttribute('aria-pressed',String(large));
      enlarge.textContent = large ? 'Side by side' : 'Enlarge';
    };
    sample(0);
  }
  show(nextOpen(-1), false);
  document.body.classList.add('ready');
})();
