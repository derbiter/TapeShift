'use strict';

// This inspects displayed stills only. Never feed display pixel values back into verification.
function setupDifferences() {
  const make = tag => document.createElement(tag);
  const all = (el, selector) => Array.from(el.querySelectorAll(selector));

  function focus(canvas) {
    // Find a quarter-width crop containing a concentration of changed pixels.
    // A coarse grid avoids treating the single brightest pixel as the subject.
    const {width:w, height:h} = canvas;
    const pixels = canvas.getContext('2d').getImageData(0,0,w,h).data;
    const bins = new Float64Array(256);
    let peak = 0, energy = 0;
    for (let y=0, p=0; y<h; y++) {
      const row = Math.floor(16*y/h)*16;
      for (let x=0; x<w; x++,p+=4) {
        const d = Math.max(pixels[p],pixels[p+1],pixels[p+2]);
        peak = Math.max(peak,d);
        bins[row+Math.floor(16*x/w)] += d*d;
        energy += d*d;
      }
    }
    if (!energy) return {same:true};
    let best = 0, left, top;
    for (let y=0; y<=12; y++) {
      for (let x=0; x<=12; x++) {
        let score = 0;
        for (let j=0; j<4; j++) for (let i=0; i<4; i++) {
          // Prefer to keep a small change away from the crop edge.
          score += bins[16*(y+j)+x+i] * ((i===1 || i===2) && (j===1 || j===2) ? 1.1 : 1);
        }
        if (score>best) {best=score;left=x;top=y;}
      }
    }
    const result = {peak};
    if (best>energy*.2 && Math.min(w,h)>=16) {
      result.crop = [Math.floor(left*w/16),Math.floor(top*h/16),Math.ceil(w/4),Math.ceil(h/4)];
      result.area = ['upper left','top center','upper right','middle left','center','middle right',
                     'lower left','bottom center','lower right'][3*Math.round(top/6)+Math.round(left/6)];
    }
    return result;
  }

  function compare(images, panel, note, exact) {
    const [a,b] = images, w = a.naturalWidth, h = a.naturalHeight;
    if (w!==b.naturalWidth || h!==b.naturalHeight || w*h>1280*720) {
      note.textContent = 'Different sizes or too large for a reliable overlay. Compare the originals.';
      return;
    }
    const diff = make('canvas');
    diff.width=w; diff.height=h;
    const ctx = diff.getContext('2d');
    ctx.drawImage(a,0,0);
    ctx.globalCompositeOperation = 'difference';
    if (ctx.globalCompositeOperation!=='difference') throw Error();
    ctx.drawImage(b,0,0);
    let region;
    try {region = focus(diff);}
    catch (_) {
      // Some browsers allow drawing local PNGs but block reading their pixels.
      region = {restricted:true};
    }
    if (region.same) {
      note.textContent = 'These stills look identical at this resolution. The original files can still differ.';
      return;
    }
    function tile(source, title) {
      const cell=make('div'), label=make('b'), canvas=make('canvas');
      const [x,y,width,height] = region.crop || [0,0,w,h];
      canvas.width=width; canvas.height=height;
      canvas.getContext('2d').drawImage(source,x,y,width,height,0,0,width,height);
      label.textContent=title;
      cell.append(label,canvas);
      panel.appendChild(cell);
    }
    if (region.crop) {
      [a,b].forEach((image,i) => {
        const box=make('canvas');
        box.width=w; box.height=h;
        box.className='focus-outline';
        box.setAttribute('aria-hidden','true');
        const pen=box.getContext('2d');
        pen.lineWidth=Math.max(4,w/110);
        pen.strokeRect(...region.crop);
        pen.lineWidth/=2;
        pen.strokeStyle='#ffbf57';
        pen.strokeRect(...region.crop);
        image.parentElement.appendChild(box);
        tile(image,'Close-up '+ 'AB'[i]);
      });
    }
    // Use extra gain for faint changes so even one-step deltas are visible.
    const gain = region.peak<4 ? 64 : region.peak<8 ? 32 : region.peak<16 ? 16 : 8;
    panel.style.setProperty('--difference-gain',String(gain));
    tile(diff,'Difference ×'+gain);
    const lead = region.restricted ? 'Only the full-frame difference is available here.' :
      region.crop ? 'Compare the boxed area in the '+region.area+'.' : 'Changes are scattered across the frame.';
    note.textContent = lead + (region.peak<24 ? ' Only subtle pixel differences here.' : '') +
      ' Brighter areas show larger changes. ' + (exact ? 'Check timing and field order.' :
        'Compression or alignment can also change pixels.');
  }

  for (const group of document.querySelectorAll('div.compare, #exact')) {
    const exact=group.id==='exact', samples=exact ? [group] : all(group,'.sample');
    const tools=group.querySelector('.tools'), panel=make('div');
    const toggle=group.querySelector('.highlight') || make('button');
    const note=group.querySelector('.explain') || make('small');
    if (exact) {
      toggle.className='highlight';
      tools.appendChild(toggle);
      note.className='explain';
      note.setAttribute('role','status');
      group.querySelector('.views').after(note);
      for (const image of all(group,'.views img')) {
        const frame=make('div');
        frame.className='focus-frame';
        image.before(frame);
        frame.appendChild(image);
      }
    }
    panel.className='difference-panel';
    panel.setAttribute('role','group');
    panel.setAttribute('aria-label','Magnified picture differences');
    note.before(panel);
    const enlarge=group.querySelector('.enlarge');
    let index=0, enabled=true, pending;
    function draw() {
      all(group,'.focus-outline').forEach(box=>box.remove());
      panel.textContent='';
      note.textContent='';
      const images=all(samples[index],'.views img');
      toggle.hidden=images.length!==2;
      toggle.setAttribute('aria-pressed',String(enabled));
      toggle.textContent=enabled ? 'Hide differences' : 'Show differences';
      if (toggle.hidden || !enabled || !group.getClientRects().length || (exact && !group.open)) return;
      if (images.some(img=>!img.complete || !img.naturalWidth)) {
        toggle.hidden=true;
        return;
      }
      try {compare(images,panel,note,exact);}
      catch (_) {note.textContent='Difference view unavailable. Check the original recordings.';}
      toggle.hidden=!panel.childElementCount;
    }
    function update() {
      cancelAnimationFrame(pending);
      pending=requestAnimationFrame(draw);
    }
    toggle.onclick=()=>{enabled=!enabled;update();};
    group.addEventListener('load',update,true);
    group.addEventListener('error',update,true);
    if (exact) {
      group.addEventListener('toggle',update);
      new MutationObserver(update).observe(group.querySelector('.views'),{subtree:true,attributeFilter:['src']});
      continue;
    }
    function sample(k) {
      index=k;
      samples.forEach((s,i)=>{s.hidden=i!==k;});
      enlarge.hidden=!samples[k].querySelector('img');
      if (samples.length>1) {
        group.querySelector('.frame-count').textContent=(k+1)+' / '+samples.length;
        group.querySelector('.back-frame').disabled=k===0;
        group.querySelector('.next-frame').disabled=k===samples.length-1;
      }
      update();
    }
    if (samples.length>1) {
      group.querySelector('.back-frame').onclick=()=>sample(index-1);
      group.querySelector('.next-frame').onclick=()=>sample(index+1);
    }
    enlarge.onclick=()=>{
      const large=group.classList.toggle('large');
      enlarge.setAttribute('aria-pressed',String(large));
      enlarge.textContent=large ? 'Side by side' : 'Enlarge';
    };
    // Release large canvases when moving to a different review card.
    const card=group.closest('.question');
    if (card) new MutationObserver(update).observe(card,{attributeFilter:['hidden']});
    if (group.closest('details')) group.closest('details').addEventListener('toggle',update);
    sample(0);
  }
}
