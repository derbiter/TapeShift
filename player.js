'use strict';

// One element provides the clock. Each selection has identical H.264 pictures
// with exactly one native-layout audio stream. No cross-origin Web Audio access.
function makePlayer() {
  const id = name => document.getElementById(name);
  const player = id('player'), video = id('vid'), seekbar = id('time');
  if (!player) return () => {};
  const tabs = player.querySelector('.segments');
  const pressed = (button, on) => button.setAttribute('aria-pressed',String(on));
  const ears = [id('hearA'), id('hearB')];
  const sides = [id('sideA'), id('sideB')];
  const message = text => {
    id('playError').hidden = !text;
    id('playError').textContent = text;
  };
  let audible = 1, run = 0, animation, serial = 0, track = 0;
  let samples, current, ready = false, fromStart = true, frame = 0;
  const channel = side => current.tracks.find(t => t.side === side && t.track === track);
  let showWaves = false;
  function asset(name) {
    if (!/^(tapeshift-av|av-[a-zA-Z0-9_-]+)$/.test(current.folder) ||
        !/^[a-f0-9]{64}\.(mp4|png)$/.test(name)) throw Error('Invalid asset');
    return './'+current.folder+'/'+name;
  }
  const buttons = Array.from(player.querySelectorAll('.transport button, #viewplay, input, select'));
  function enable(on) {
    ready = on;
    buttons.forEach(b => {b.disabled = !on;});
  }
  function controls() {
    ears.forEach((button,i) => {
      const active = !!channel(i) && i === audible;
      pressed(button,active);
      button.disabled = !ready || !channel(i);
      sides[i].setAttribute('aria-current',String(active));
      sides[i].textContent = 'AB'[i] + (active ? ' · Audio' : '');
    });
    id('alternate').disabled = !ready || !channel(0) || !channel(1);
    id('loop').disabled = !!run;
  }
  function mode(n) {
    run = n;
    video.loop = !run && id('loop').checked;
    id('loop').disabled = !!run;
    pressed(id('alternate'),!!run);
    id('alternate').textContent = ['Play A then B','A · 1 of 2 · Stop','B · 2 of 2 · Stop'][run];
  }
  function timecode(seconds) {
    const ms = Math.round(seconds*1000);
    const two = n => String(n).padStart(2,'0');
    return two(Math.floor(ms/3600000))+':'+two(Math.floor(ms/60000)%60)+':'+
      two(Math.floor(ms/1000)%60)+'.'+String(ms%1000).padStart(3,'0');
  }
  function clock(n) {
    if (!current) return;
    frame = Math.max(0,Math.min(current.frames-1,n));
    const text = current.starts.map((start,i) => 'AB'[i]+' '+timecode((start+frame)/current.rate)+
      ' · Frame '+(start+frame)).join('    ');
    id('clock').textContent = text;
    seekbar.value = frame;
    seekbar.setAttribute('aria-valuetext',text);
    const position = 100*frame/Math.max(1,current.frames-1)+'%';
    id('cursor').style.left = id('played').style.width = position;
    id('stepBack').disabled = !ready || frame === 0;
    id('stepNext').disabled = !ready || frame === current.frames-1;
  }
  function seek(n,rewind=false) {
    if (!ready) return;
    mode(0);
    video.pause();
    fromStart = rewind;
    clock(n);
    // Aim inside the frame, away from browser rounding at its boundary.
    video.currentTime = (frame+.5)/current.rate;
  }
  function tick() {
    if (video.paused || video.ended || !ready) return;
    clock(Math.floor(video.currentTime*current.rate));
    animation = requestAnimationFrame(tick);
  }
  function play(rewind=false) {
    if (!ready) return;
    video.muted = !channel(audible);
    if (rewind || fromStart || video.ended || frame === current.frames-1) video.currentTime = 0;
    fromStart = false;
    video.playbackRate = Number(id('speed').value);
    const key = serial;
    video.play().catch(error => {
      if (key === serial && error.name !== 'AbortError') {
        mode(0);
        message('Playback blocked. Open this report in a current browser and press Play.');
      }
    });
  }
  function toggle() {
    mode(0);
    if (video.paused) play(); else video.pause();
  }
  video.onplay = () => {
    id('play').textContent = 'Ⅱ Pause';
    cancelAnimationFrame(animation);
    tick();
  };
  video.onpause = () => {
    id('play').textContent = '▶ Play';
    cancelAnimationFrame(animation);
  };
  video.onended = () => {
    if (run === 1) {
      mode(2);
      switchTo(1,0,true);
    } else {
      clock(current.frames-1);
      mode(0);
      fromStart = true;
    }
  };
  id('alternate').onclick = () => {
    if (run) { video.pause(); mode(0); return; }
    id('speed').value = '1';
    mode(1);
    switchTo(0,0,true);
  };
  ears.forEach((b,i) => b.onclick = () => {
    mode(0);
    switchTo(i,video.currentTime,!video.paused);
  });
  id('play').onclick = id('viewplay').onclick = toggle;
  id('replay').onclick = () => {mode(0); play(true);};
  id('loop').onchange = () => mode(0);
  id('speed').onchange = e => {video.playbackRate = Number(e.target.value);};
  id('cue').onclick = () => seek(current.cue,true);
  id('stepBack').onclick = () => seek(frame-1);
  id('stepNext').onclick = () => seek(frame+1);
  seekbar.oninput = e => seek(Number(e.target.value));
  document.addEventListener('keydown',e => {
    if (!ready || player.hidden || e.ctrlKey || e.metaKey || e.altKey ||
        ['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName) ||
        e.target.closest('#technical')) return;
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      seek(frame+(e.key === 'ArrowLeft' ? -1 : 1));
    } else if (e.code === 'Space' && !['BUTTON','SUMMARY','A'].includes(e.target.tagName)) {
      e.preventDefault();
      toggle();
    }
  });

  id('audioTrack').onchange = e => {
    mode(0);
    track = Number(e.target.value);
    switchTo(channel(audible) ? audible : 1-audible,video.currentTime,!video.paused);
  };
  id('waveToggle').onclick = () => {
    showWaves = !showWaves;
    rail();
  };
  function rail() {
    const s = current, canvas = id('waves'), ranges = id('ranges');
    ranges.textContent = '';
    const pcm = channel(0)?.pcm;
    const exact = pcm && s.kind === 'Sound block';
    const spans = exact ? [[pcm.first*s.rate,pcm.end*s.rate]] : s.marks;
    for (const [start,end] of spans) {
      const mark = document.createElement('span');
      mark.style.left = (100*start/s.frames)+'%';
      mark.style.width = (100*(end-start)/s.frames)+'%';
      ranges.appendChild(mark);
    }
    id('listen').hidden = !s.tracks.length;
    const notes = [...s.notes];
    const tracks = [channel(0),channel(1)];
    tracks.forEach((t,i) => {
      if (!t) return;
      const silent = t.peaks.every(lane => lane.every(v => !v));
      notes.push('AB'[i]+' · '+t.layout+' · '+t.rate+' Hz'+(silent ? ' · no measurable peaks' : ''));
    });
    if (pcm) notes.push('First different PCM samples · A '+pcm.a+' · B '+pcm.b+
      '. First to last change in this sample · '+pcm.first.toFixed(4)+'–'+pcm.end.toFixed(4)+' s. Gaps may match.');
    id('trackInfo').textContent = notes.join('    ');
    canvas.hidden = !s.tracks.length || !showWaves;
    pressed(id('waveToggle'),!canvas.hidden);
    id('rail').classList.toggle('wave',!canvas.hidden);
    if (canvas.hidden) return;
    const g = canvas.getContext('2d'), w = canvas.width, h = canvas.height;
    g.fillStyle = '#183540';
    g.fillRect(0,0,w,h);
    tracks.forEach((t,k) => {
      if (!t) return;
      const height = h/2/t.channels;
      t.peaks.forEach((wave,j) => {
        const y = h*k/2 + height*(j+.5), scale = w/wave.length;
        g.fillStyle = '#387179';
        g.fillRect(0,y,w,1);
        g.fillStyle = k ? '#9bd5f7' : '#94e4c9';
        wave.forEach((v,i) => {
          if (v === null) return;
          const bar = Math.max(.5,v*height/200);
          g.fillRect(i*scale,y-bar,Math.max(1,scale-1),2*bar);
        });
      });
    });
  }
  function coverage(s) {
    // Overlapping context windows count once, including when a long change
    // is only a little longer than the playback budget for one excerpt.
    function union(spans) {
      let last = 0, length = 0;
      for (const [x,y] of spans.sort((a,b) => a[0]-b[0])) {
        length += Math.max(0,y-Math.max(last,x));
        last = Math.max(last,y);
      }
      return length;
    }
    const group = samples.filter(x => x.event === s.event);
    const shown = union(group.flatMap(x => x.marks.map(([a,b]) => [x.starts[0]+a,x.starts[0]+b])));
    const context = union(group.map(x => [x.starts[0],x.starts[0]+x.frames]))-shown;
    const missing = s.total-shown;
    const seconds = n => Number((n/s.rate).toFixed(3));
    let text = s.kind+' · '+seconds(s.frames)+' s excerpt. ';
    if (!s.total) {
      text += 'Only the aligned section is shown. Check each original recording for material outside it.';
    } else {
      text += 'Across this selection, ';
      if (s.total <= 5) text += shown+' of '+s.total+' marked frame'+(s.total === 1 ? '' : 's')+' shown.';
      else text += seconds(shown)+' of '+seconds(s.total)+' flagged seconds shown.';
      if (missing) text += ' '+seconds(missing)+' s omitted.';
      text += ' '+seconds(context)+' s of context.';
    }
    if (s.kind === 'Sound block') text += ' Scan blocks are approximate. Orange shows the first to last PCM change when available.';
    if (s.kind === 'Sound tail') text += ' Orange marks frames where sound may end early. Check the timing notes for each track.';
    if (s.kind.startsWith('DV repetition')) text += ' Picture and embedded DV audio repeat. A separate audio track may differ.';
    if (s.kind.startsWith('DV')) text += ' Estimated alignment. Damage may be concealed.';
    if (s.concealed) text += ' Decoder concealment reported.';
    if (!s.tracks.length) text += ' No playable audio.';
    if (showWaves && s.tracks.length) text += ' Same scale · A above B · stereo left above right.';
    id('coverage').textContent = text;
  }
  function reset() {
    serial++;
    mode(0);
    enable(false);
    video.pause();
    video.muted = true;
    video.onloadedmetadata = video.onerror = null;
    video.removeAttribute('src');
    video.load();
    current = null;
    message('');
  }
  function switchTo(side, seconds, resume) {
    const token = ++serial;
    const source = channel(side);
    audible = side;
    video.pause();
    video.muted = true;
    enable(false);
    message('');
    controls();
    rail();
    coverage(current);
    video.onerror = () => {
      if (token !== serial) return;
      mode(0);
      enable(false);
      message('Movie unavailable. Keep the media folder beside the HTML. Inspect the stills or original recordings.');
    };
    video.onloadedmetadata = () => {
      if (token !== serial) return;
      video.currentTime = seconds;
      video.playbackRate = Number(id('speed').value);
      clock(Math.floor(seconds*current.rate));
      enable(true);
      controls();
      clock(frame);
      if (resume) { fromStart = false; play(seconds === 0); }
    };
    video.src = asset(source ? source.file : current.picture);
    video.load();
  }
  function stills() {
    const list = current.stills;
    id('exact').hidden = !list.length;
    id('exact').open = list.length > 0 && ['Picture','DV picture marker'].includes(current.kind);
    if (!list.length) return;
    function display(n) {
      const {frame:offset,images} = list[n];
      id('priorStill').disabled = n === 0;
      id('nextStill').disabled = n === list.length-1;
      id('priorStill').onclick = () => display(n-1);
      id('nextStill').onclick = () => display(n+1);
      id('stillCount').textContent = 'A · Frame '+(current.starts[0]+offset)+'    B · Frame '+(current.starts[1]+offset);
      ['stillA','stillB'].forEach((name,i) => {
        const img = id(name);
        img.onerror = () => message('Source still missing. Inspect the original frame.');
        img.src = asset(images[i]);
      });
    }
    display(Math.max(0,list.findIndex(x => x.frame === current.cue)));
  }
  function load(index) {
    reset();
    current = samples[index];
    const s = current;
    Array.from(tabs.children).forEach((el,i) => pressed(el,i === index));
    const indices = Array.from(new Set(s.tracks.map(t => t.track))).sort();
    const menu = id('audioTrack');
    menu.textContent = '';
    indices.forEach(i => menu.add(new Option('Track '+(i+1),String(i))));
    menu.hidden = indices.length < 2;
    track = indices.find(i => s.tracks.some(t => t.track === i && t.pcm)) ?? indices[0] ?? 0;
    menu.value = String(track);
    const pcm = channel(0)?.pcm;
    showWaves = s.kind.startsWith('Sound') || s.kind.startsWith('DV repetition') || s.kind === 'DV audio marker' || !!pcm;
    if (s.kind === 'Sound block' && pcm && s.label === 'Change') s.cue = Math.floor(pcm.first*s.rate);
    id('cue').textContent = s.label === 'Change' ? 'Go to change' : 'Go to '+s.label.toLowerCase();
    seekbar.max = s.frames-1;
    clock(s.cue);
    stills();
    fromStart = true;
    switchTo(channel(1) ? 1 : 0,(s.cue+.5)/s.rate,false);
  }
  return card => {
    reset();
    const slot = card && card.querySelector('.player-slot');
    player.hidden = !slot;
    if (!slot) return;
    slot.appendChild(player);
    samples = Array.from(card.querySelectorAll('template.excerpt'), source => JSON.parse(source.dataset.info));
    tabs.textContent = '';
    tabs.hidden = samples.length < 2;
    samples.forEach((s,i) => {
      const button = document.createElement('button');
      button.textContent = (s.label === 'Change' ? s.kind : s.label)+' · '+timecode(s.starts[0]/s.rate);
      button.onclick = () => load(i);
      tabs.appendChild(button);
    });
    id('speed').value = '1';
    load(0);
  };
}
