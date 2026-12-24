// Named lines keep a fixed rest frame. Otherwise follow the native sample.
window.bindFluxWindow = (pick,initial,colors) => {
  "use strict";
  const $=id=>document.getElementById(id);
  const panel=$("flux-map"), chart=$("window-chart"), key=$("window-key");
  const section=$("flux-window"), tabs=[...section.querySelectorAll('[role="tab"]')];
  const line=$("flux-line"), speed=$("flux-span"), difference=$("flux-difference");
  const reading=$("window-reading"), fmt=(v,n=5)=>Number(v.toPrecision(n));
  let centre=initial, data, sample, pending, at, project;
  const tip=document.createElement("output");
  tip.className="window-tip";
  tip.hidden=true;
  chart.after(tip);
  chart.onpointerleave=()=>{ tip.hidden=true; };
  const marker=document.createElement("div");
  marker.className="window-marker";
  chart.after(marker);
  function linkWindow() {
    const link=$("flux-link"), url=new URL(link.href);
    const params=url.searchParams;
    params.set("region",section.dataset.region);
    if (line.value) params.set("centre",line.value);
    else params.delete("centre");
    params.set("span",speed.value);
    if (difference.checked) params.set("wings","1");
    else params.delete("wings");
    if (section.open) params.delete("collapsed");
    else params.set("collapsed","1");
    link.href=url;
  }
  const scale=$("scale");
  scale.addEventListener("change",draw);
  panel.addEventListener("themechange",draw);

  function draw() {
    if (!data || !section.open) return;
    const {waves:w,flux,radius:r,radii,shells}=data, end=w.length-1;
    const width=chart.clientWidth, left=65, right=width-15, top=92, bottom=240;
    chart.width=2*width;
    chart.height=530;
    const c=chart.getContext("2d");
    c.scale(2,2);
    c.font="11px system-ui";
    const x=v=>left+(right-left)*(v-w[0])/(w[end]-w[0]);
    project=x;
    at=px=>w[0]+(w[end]-w[0])*(px-left)/(right-left);
    const text=(s,a,b,align="right",ink=colors.muted)=>{
      c.textAlign=align; c.fillStyle=ink; c.fillText(s,a,b);
    };
    function trace(values,y,ink,weight=1.5) {
      c.strokeStyle=ink; c.lineWidth=weight; c.beginPath();
      let start=true;
      values.forEach((v,i)=>{
        if (v==null) { start=true; return; }
        if (start) c.moveTo(x(w[i]),y(v));
        else c.lineTo(x(w[i]),y(v));
        start=false;
      });
      c.stroke();
    }
    const ticks=width<620?2:6, lo=Math.min(...flux), hi=Math.max(...flux);
    c.fillStyle=colors.background; c.fillRect(left,10,right-left,58);
    text("Jy",left-8,43);
    text(fmt(hi,4),left-8,17); text(fmt(lo,4),left-8,68);
    trace(flux,v=>65-52*(v-lo)/(hi-lo||1),colors.positive);
    const formation=section.dataset.region==="formation", diff=formation && difference.checked;
    const limits=radii.filter(Boolean).flat();
    let low=limits.length ? Math.min(...limits) : 1;
    let high=limits.length ? Math.max(...limits) : r.at(-1);
    if (formation || high===low) { low=1; high=r.at(-1); }
    const {forward:expand,inverse:unexpand}=window.radiusAxis;
    const y=v=>bottom-(bottom-top)*(expand(v)-expand(low))/(expand(high)-expand(low));
    c.fillStyle=colors.background; c.fillRect(left,top,right-left,bottom-top);
    let rows;
    if (formation) {
      rows=shells.map((row,i)=>{
        const t=(w[i]-w[0])/(w[end]-w[0]);
        return row.map((v,j)=>diff ? v-((1-t)*shells[0][j]+t*shells[end][j]) :
          (flux[i]>0 ? 100*v/flux[i] : 0));
      });
      let peak=0;
      for (const row of rows) for (const v of row) peak=Math.max(peak,Math.abs(v));
      const [red,green,blue]=colors.neutral;
      rows.forEach((row,i)=>{
        const a=i ? (x(w[i-1])+x(w[i]))/2 : left;
        const b=i<end ? (x(w[i+1])+x(w[i]))/2 : right;
        for (let j=0;j<r.length-1;j++) {
          const t=Math.asinh(100*Math.abs(row[j])/(peak||1))/Math.asinh(100);
          const endColor=row[j]<0 ? colors.deficit : colors.excess;
          c.fillStyle="rgb("+(red+(endColor[0]-red)*t)+","+(green+(endColor[1]-green)*t)+","+
            (blue+(endColor[2]-blue)*t)+")";
          c.fillRect(a,y(r[j+1]),b-a+.4,y(r[j])-y(r[j+1])+.35);
        }
      });
      key.textContent=(diff ? "Cyan excess / coral deficit relative to a straight line between the two edge samples. Peak |ΔFν| = "+fmt(peak)+" Jy per shell. "
        : "Cyan positive / coral negative flux per shell. Peak magnitude "+fmt(peak)+"%. ")+
        "Asinh scale. Continuum and blends can contribute. ";
    } else {
      key.textContent="The wavelength-dependent photosphere uses the half-flux radius from dFR_DATA. ";
    }
    for (let i=0;i<=4;i++) {
      const v=unexpand(expand(low)+i*(expand(high)-expand(low))/4);
      text(fmt(v),left-8,y(v)+3);
    }
    text("R / Rᵢₙ",left-8,84);
    for (let i=0;i<=ticks;i++) {
      const v=w[0]+(w[end]-w[0])*i/ticks;
      const align=i===0?"left":i===ticks?"right":"center";
      text(v.toFixed(2)+" Å",x(v),258,align);
      text(Math.round((v/centre-1)*299792.458)+" km/s",x(v),83,align);
    }
    if (limits.length) {
      c.setLineDash([3,3]);
      for (const j of [0,2]) trace(radii.map(a=>a?.[j]),y,colors.bounds,1);
      c.setLineDash([]);
      const half=radii.map(a=>a?.[1]);
      if (formation) trace(half,y,colors.background,4);
      trace(half,y,colors.half,2);
      key.textContent+="Gold R50 · dashed bounds enclose the middle 80% of total flux · "+scale.selectedOptions[0].text.toLowerCase()+" radius. ";
    }
    key.textContent+="Click to inspect. "+w.length+" of "+data.native_count+" native samples shown.";
    chart.onpointermove=event=>{
      const px=event.offsetX, py=event.offsetY;
      tip.hidden=px<left || px>right || py>bottom;
      if (tip.hidden) return;
      const wave=at(px);
      const i=w.reduce((j,v,k)=>Math.abs(v-wave)<Math.abs(w[j]-wave)?k:j,0);
      let value=fmt(w[i],8)+" Å · "+fmt(flux[i])+" Jy";
      if (formation && py>=top) {
        const j=Math.max(0,Math.min(r.length-2,r.findIndex(v=>y(v)<=py)-1));
        value+=" · "+fmt(r[j],6)+"–"+fmt(r[j+1],6)+" Rᵢₙ · "+fmt(rows[i][j],4)+(diff?" Jy ΔFν":"%");
      } else if (radii[i]) value+=" · R50 "+fmt(radii[i][1],6)+" Rᵢₙ";
      tip.textContent=value;
      tip.style.top=py>140?"8px":"165px";
    };
    mark();
  }
  function mark() {
    if (!data || !section.open) return;
    marker.hidden=!sample || sample.wavelength<data.waves[0] || sample.wavelength>data.waves.at(-1);
    if (!marker.hidden) marker.style.left=project(sample.wavelength)+"px";
    const offset=sample && centre!==sample.wavelength ? "   ·   Sample "+fmt(sample.wavelength,8)+" Å" : "";
    reading.textContent="Centre "+fmt(centre,8)+" Å"+offset+(sample?.radii ?
      "   ·   R50 "+fmt(sample.radii[1],6)+" Rᵢₙ   ·   middle 80% from "+
      fmt(sample.radii[0],6)+" to "+fmt(sample.radii[2],6)+" Rᵢₙ" : " · No unique cumulative region for this sample");
  }
  function selectTab(tab) {
    for (const button of tabs) {
      button.setAttribute("aria-selected",button===tab);
      button.tabIndex=button===tab ? 0 : -1;
    }
    section.dataset.region=tab.value;
    $("window-body").setAttribute("aria-labelledby",tab.id);
    $("flux-contrast").hidden=tab.value!=="formation";
    tip.hidden=true;
    linkWindow();
    draw();
    panel.dispatchEvent(new Event("region"));
  }
  for (const tab of tabs) {
    tab.onclick=()=>selectTab(tab);
    tab.onkeydown=event=>{
      const index=tabs.indexOf(tab);
      const next={ArrowLeft:(index+tabs.length-1)%tabs.length,ArrowRight:(index+1)%tabs.length,
                  Home:0,End:tabs.length-1}[event.key];
      if (next===undefined) return;
      event.preventDefault();
      tabs[next].focus();
      selectTab(tabs[next]);
    };
  }
  section.ontoggle=()=>{
    linkWindow();
    panel.dispatchEvent(new Event("region"));
    if (!section.open) return;
    if (data) draw();
    else if (!pending && (sample || line.value)) update();
  };
  async function update() {
    pending?.abort();
    pending=null;
    data=null;
    linkWindow();
    marker.hidden=tip.hidden=true;
    if (!section.open) return;
    // Keep the previous plot's space while tracking across the spectrum.
    chart.setAttribute("aria-busy","true");
    reading.textContent="Reading radial flux…";
    const controller=pending=new AbortController();
    try {
      const params=new URLSearchParams({wavelength:centre,speed:speed.value,revision:panel.dataset.revision});
      const response=await fetch(panel.dataset.url+"?"+params,{signal:controller.signal});
      if (!response.ok) throw new Error();
      const result=await response.json();
      if (controller.signal.aborted) return;
      data=result;
      chart.hidden=false;
      draw();
    } catch (error) {
      if (!controller.signal.aborted) {
        chart.hidden=true;
        key.textContent="";
        reading.textContent="No matching interval. Try a wider span or reload after a run.";
      }
    } finally {
      if (pending===controller) {
        pending=null;
        chart.removeAttribute("aria-busy");
      }
    }
  }
  function syncSample() {
    if (!line.value && sample && (centre!==sample.wavelength || (!data && !pending))) {
      centre=sample.wavelength;
      update();
    } else mark();
  }
  function selectLine(wave) {
    line.value=String(wave);
    if (!line.value) {
      // A custom spectrum line has no catalogue entry. Wait for its native sample.
      line.value="";
      return;
    }
    centre=wave;
    update();
  }
  chart.onclick=e=>{ if (data) pick(Math.max(data.waves[0],Math.min(data.waves.at(-1),at(e.offsetX)))); };
  $("flux-centre").onclick=()=>{
    line.value="";
    line.onchange();
  };
  line.onchange=()=>{
    if (!line.value) {
      linkWindow();
      syncSample();
      return;
    }
    const wave=Number(line.value);
    selectLine(wave);
    pick(wave);
  };
  speed.onchange=update;
  difference.onchange=()=>{ linkWindow(); draw(); };
  panel.addEventListener("sample",e=>{ sample=e.detail; syncSample(); });
  new ResizeObserver(draw).observe(chart);
  const params=new URLSearchParams(location.search);
  section.open=params.get("collapsed")!=="1";
  if (Array.from(speed.options).some(o=>o.value===params.get("span"))) speed.value=params.get("span");
  difference.checked=params.get("wings")==="1";
  selectTab(tabs.find(tab=>tab.value===params.get("region")) || tabs[0]);
  const saved=Number(params.get("centre"));
  if (saved>0 && Number.isFinite(saved)) selectLine(saved);
  return selectLine;
};
