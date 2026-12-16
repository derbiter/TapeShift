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

  function download(content, name, type) {
    const url = URL.createObjectURL(new Blob([content], {type}));
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url),30000);
  }
  const digest = document.querySelector('meta[name="tapeshift-report"]').content;
  const csv = byId('events-csv');
  if (csv) csv.onclick = () => {
    // Keep full paths and embedded punctuation intact in spreadsheet programs.
    const field = value => {
      const s = String(value);
      return '"' + (/^\s*[=+\-@]/.test(s) ? "'" : '') + s.replace(/"/g,'""') + '"';
    };
    const rows = [['Original path','Priority','Event','First frame','End frame (exclusive)',
      'Time in','Time out (exclusive)','Evidence','Action']];
    for (const source of all('.source-check')) {
      const name = source.querySelector('summary code').textContent;
      for (const e of all('.dv-event[data-kind]',source)) {
        rows.push([name,source.dataset.priority,e.querySelector('b').textContent,
          e.dataset.start,e.dataset.end,e.dataset.in,e.dataset.out,e.querySelector('small').textContent,
          source.querySelector('p').textContent]);
      }
    }
    download('\uFEFF'+rows.map(row => row.map(field).join(',')).join('\r\n')+'\r\n',
      'TapeShift-events-'+digest.slice(0,10)+'.csv','text/csv;charset=utf-8');
  };
  const listening = all('.listen audio');
  for (const audio of listening) {
    audio.onplay = () => listening.forEach(peer => {if (peer !== audio) peer.pause();});
    audio.onerror = () => {
      audio.nextElementSibling.textContent = 'Could not play the saved audio. Keep the playback folder beside the page or rebuild the excerpt.';
    };
  }

  const cards = all('.question');
  setupDifferences();
  if (!cards.length) {
    document.body.classList.add('ready');
    return;
  }
  const playback = makePlayer();
  const ids = cards.map(c => c.dataset.key);
  const key = 'TapeShift/2/' + digest;
  const hint = byId('status'), jump = byId('jump');
  const suggestion = card => card.querySelector('.suggestion').textContent;
  const actions = cards.map(card => [suggestion(card),card.dataset.alternative,'Decide later']);
  const controls = ['primary','secondary','later'];
  const valid = list => Array.isArray(list) && list.length === cards.length &&
    list.every((v,i) => v === 'Pending' || actions[i].includes(v));
  const matches = data => data && data.schema === 'tapeshift.review/2' && data.report === digest &&
    JSON.stringify(ids) === JSON.stringify(data.keys) && valid(data.choices);
  let votes = cards.map(() => 'Pending'), current = 0;
  const history = [];
  function state() {
    return {schema:'tapeshift.review/2', report:digest, keys:ids, choices:votes};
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
      if (votes[j] === 'Pending') return j;
    }
    return cards.length;
  }
  const locations = card => all('.location',card).map(el => el.textContent);
  const needsCheck = i => votes[i] === 'Decide later' || votes[i] === 'Flag for inspection';
  function checklist() {
    const list = byId('checklist');
    list.textContent = '';
    cards.forEach((card,i) => {
      const row = document.createElement('li'), button = document.createElement('button');
      button.textContent = (i+1) + ' · ' + votes[i] + ' · ' + card.querySelector('.category').textContent;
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
      jump.options[k].textContent = (k+1) + ' · ' + card.querySelector('.category').textContent + ' · ' + votes[k];
    });
    const count = value => votes.filter(v => v === value).length;
    const done = votes.length - count('Pending') - count('Decide later');
    byId('bar').value = done;
    byId('progress').textContent = done + ' of ' + cards.length + ' decided' + (count('Decide later') ? ' · ' + count('Decide later') + ' later' : '');
    listening.forEach(audio => audio.pause());
    playback(cards[i]);
    byId('finish').hidden = !finish;
    byId('choices').hidden = finish;
    byId('hint').hidden = finish;
    byId('undo').disabled = !history.length;
    byId('prev').disabled = i === 0;
    byId('next').disabled = finish || (i === cards.length-1 && nextOpen(i) === i);
    byId('next').textContent = i === cards.length-1 && !count('Pending') ? 'Summary ›' : 'Next ›';
    jump.selectedIndex = finish ? -1 : i;
    jump.hidden = finish;
    document.querySelector('.votes').hidden = finish;
    if (finish) {
      const more = count('Pending') || votes.some((_,k) => needsCheck(k));
      byId('checklist').closest('details').open = true;
      byId('finish').querySelector('h2').textContent = more ? 'Some items need another look.' : 'You’ve reviewed every suggestion.';
      const flagged = cards.filter((c,k) => c.classList.contains('kind-copy') && votes[k] === suggestion(c)).length;
      const inspect = count('Flag for inspection');
      byId('results').textContent = (done-flagged-inspect)+' keep · '+flagged+(flagged===1 ? ' flagged export · ' : ' flagged exports · ')+
        inspect+' for inspection · '+count('Decide later')+' for later · '+count('Pending')+' pending.';
      byId('followup').textContent = (more ? 'Keep recordings marked for inspection or later review. ' : '') +
        (flagged ? 'You flagged ' + flagged + (flagged === 1 ? ' export' : ' exports') +
          '. Verify backups and editing project links before considering any cleanup. ' : 'Keep all recordings. ') +
        'Choose Save review to download your decisions.';
      byId('again').textContent = more ? 'Revisit open questions' : 'Review choices';
      checklist();
    } else {
      const copy = cards[i].classList.contains('kind-copy');
      byId('advice').textContent = copy ? 'Flag export A for review?' : 'Does this need another look?';
      byId('hint').textContent = (copy ?
        'Flagging lists A for review and keeps B as the reference.' :
        'Keep closes this item. Flag for inspection adds it to your follow-up list.') +
        ' Only your notes change. Files and Finder tags stay untouched.';
      controls.forEach((name,j) => {
        const label = actions[i][j];
        byId(name).textContent = label;
        byId(name).setAttribute('aria-pressed', String(votes[i] === label));
      });
    }
    if (navigate) {
      const target = finish ? byId('finish') : cards[i].querySelector('h2');
      target.tabIndex = -1;
      target.focus({preventScroll:true});
      if (target.getBoundingClientRect().top < 0 || window.scrollY > 60) window.scrollTo(0,0);
    }
  }
  controls.forEach((name,j) => {
    byId(name).onclick = () => {
      if (current >= votes.length) return;
      history.push([current,votes[current]]);
      votes[current] = actions[current][j];
      persist();
      show(nextOpen(current));
    };
  });
  for (const button of all('.go-item')) button.onclick = () => {
    for (const id of ['originals','availability']) {
      if (byId(id)) byId(id).open = false;
    }
    show(Number(button.dataset.item));
    cards[current].scrollIntoView({block:'start'});
  };
  byId('prev').onclick = () => show(current-1);
  byId('next').onclick = () => show(current+1 === cards.length ? nextOpen(current) : current+1);
  byId('choices').onclick = () => show(cards.length);
  byId('again').onclick = () => show(Math.max(0,votes.findIndex((vote,i) => vote === 'Pending' || needsCheck(i))));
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
      files:locations(card), finding:card.querySelector('.category').textContent, suggestion:suggestion(card), decision:votes[i],
      roles:all('.file b',card).map(b => b.textContent),
      title:card.querySelector('h2').textContent,
      reason:card.querySelector('.why').textContent,
      notes:all('.file small',card).map(el => el.textContent)
    }));
    data.notice = 'Review notes only. No changes to recordings or tags. No approval for deletion.';
    download(JSON.stringify(data,null,2),'TapeShift-review-'+digest.slice(0,10)+'.json','application/json');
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
      if (data && data.schema === 'tapeshift.review/1') {
        hint.textContent = 'This saved review used older choices. Review the new questions separately. No choices changed.';
        return;
      }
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

  show(nextOpen(-1), false);
  document.body.classList.add('ready');
})();
