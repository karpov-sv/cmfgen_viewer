(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const panel = $("flux-map"), input = $("flux-wave"), follow = $("flux-track");
  const link = $("flux-link"), chart = $("flux-chart"), disk = $("flux-disk");
  const fmt = (x, digits=5) => Number(x.toPrecision(digits)).toString();
  const scale=$("scale");
  let selected, positions;
  let pending, timer, current;

  // Only the spectrum page follows system appearance. The cutaway stays dark.
  const scheme=window.matchMedia("(prefers-color-scheme: dark)");
  const spectrum=panel.closest(".spectrum-panel");
  function readColors() {
    const css=getComputedStyle(panel);
    const color=name=>css.getPropertyValue("--flux-"+name).trim();
    const light=spectrum && !scheme.matches;
    return {
      text:color("text"), muted:color("muted"), border:color("control-border"),
      background:spectrum ? color("control") : "#101e33",
      positive:light ? "#087e98" : "#62d6e8", negative:light ? "#c34a33" : "#ffae85",
      half:light ? "#935700" : "#ffcb82", bounds:light ? "#394960bb" : "#bfd4f2aa",
      neutral:light ? [248,249,250] : spectrum ? [33,37,41] : [11,21,39],
      excess:light ? [0,145,173] : [61,226,245],
      deficit:light ? [210,72,48] : [253,115,88]
    };
  }

  const colors=readColors();

  function drawShells(data) {
    const canvas = chart.getContext("2d");
    const width = chart.clientWidth || 460;
    if (chart.width!==width*2) chart.width=width*2;
    canvas.setTransform(2,0,0,2,0,0);
    canvas.clearRect(0,0,width,100);
    const r = data.radius, y = data.percent;
    const high = Math.max(0,...y), low = Math.min(0,...y);
    const axis=window.radiusAxis, end=axis.forward(r.at(-1));
    canvas.font = "11px system-ui";
    const topLabel=fmt(high,3)+"%", bottomLabel=fmt(low,2)+"%";
    const leftEdge=Math.ceil(Math.max(canvas.measureText(topLabel).width,canvas.measureText(bottomLabel).width))+8;
    const x = value => leftEdge + (width-leftEdge-8)*axis.forward(value)/end;
    positions=r.map(x);
    const height = v => 74 - 54*(v-low)/(high-low || 1);
    canvas.fillStyle = colors.muted;
    canvas.textAlign = "right";
    canvas.fillText(topLabel,leftEdge-5,24);
    canvas.fillText(bottomLabel,leftEdge-5,76);
    canvas.fillText(fmt(r.at(-1),4)+" Rᵢₙ",width-6,94);
    canvas.textAlign = "left";
    canvas.fillText("1",leftEdge,94);
    canvas.textAlign="center";
    canvas.fillText(fmt(axis.inverse(end/2)),(leftEdge+width-8)/2,94);
    canvas.fillStyle = colors.border;
    canvas.fillRect(leftEdge,height(0),width-leftEdge-8,1);
    // Each dFR record contains contributions already integrated across each shell.
    for (let i=0; i<r.length; i++) {
      const left=positions[i], right=positions[i+1] ?? left;
      canvas.fillStyle=i===selected ? colors.text : y[i]<0 ? colors.negative : colors.positive;
      canvas.fillRect(left,height(0),Math.max(1,right-left-.6),height(y[i])-height(0));
    }
    if (selected!=null) {
      const px=positions[selected];
      canvas.fillStyle=colors.text;
      canvas.fillRect(px,16,1,62);
      canvas.beginPath();
      canvas.arc(px,height(y[selected]),3,0,2*Math.PI);
      canvas.fill();
      canvas.strokeStyle=colors.background;
      canvas.stroke();
      const value="Depth "+(r.length-selected)+" · "+fmt(r[selected],6)+" Rᵢₙ · "+fmt(y[selected])+"%";
      $("flux-shell").textContent=value;
      chart.setAttribute("aria-valuenow",selected+1);
      chart.setAttribute("aria-valuetext",value);
    }
    if (!data.radii) return;
    const half = x(data.half);
    canvas.fillStyle=colors.half;
    canvas.fillRect(half,5,1,72);
    canvas.textAlign=half>width/2?"right":"left";
    canvas.fillText("50% · "+fmt(data.half)+" Rᵢₙ",half+(half>width/2?-5:5),12);
  }

  function drawDisk({impact:p, intensity}) {
    const ctx=disk.getContext("2d");
    const peak=Math.max(0,...intensity) || 1;
    // Keep a useful field of view even when an extremely faint wind extends far out.
    const edge=intensity.findLastIndex(v=>v>peak*.001);
    const extent=Math.min(p.at(-1), Math.max(1.3,1.15*p[Math.max(0,edge)]));
    ctx.clearRect(0,0,270,270);
    const gradient=ctx.createRadialGradient(135,135,0,135,135,135*p.at(-1)/extent);
    p.forEach((v,i)=>{
      const light=Math.sqrt(Math.max(0,intensity[i]/peak));
      gradient.addColorStop(v/p.at(-1), "rgb("+[6+220*light,11+230*light,23+232*light].join(",")+")");
    });
    ctx.fillStyle=gradient;
    ctx.beginPath(); ctx.arc(135,135,135,0,Math.PI*2); ctx.fill();
    $("flux-size").textContent="√(I / Iₘₐₓ) · ±"+fmt(extent,3)+" Rᵢₙ";
  }

  function show(data) {
    if (!(data.flux>0)) throw new Error("No positive flux");
    data.percent=data.contributions.map(x=>100*(x/data.flux));
    data.half=data.radii?.[1];
    chart.setAttribute("aria-valuemax",data.radius.length);
    if (selected==null) selected=data.percent.indexOf(Math.max(...data.percent));
    drawShells(data);
    drawDisk(data);
    $("flux-reading").textContent=fmt(data.wavelength,8)+" Å · "+fmt(data.flux)+" Jy at 1 kpc";
    if (document.activeElement!==input) input.value=fmt(data.wavelength,10);
    const url=new URL(link.href);
    url.searchParams.set("wavelength",data.wavelength);
    link.href=url;
    link.hidden=false;
    current=data;
    panel.dispatchEvent(new CustomEvent("sample",{detail:data}));
  }

  async function load(wave) {
    pending?.abort();
    pending=new AbortController();
    try {
      if (!(wave>=Number(input.min) && wave<=Number(input.max))) throw new Error();
      const response=await fetch(panel.dataset.url+"?revision="+panel.dataset.revision+"&wavelength="+encodeURIComponent(wave),
                                 {signal:pending.signal});
      if (!response.ok) throw new Error();
      show(await response.json());
    } catch (error) {
      if (error.name==="AbortError") return;
      $("flux-reading").textContent="No matching data. Check the wavelength or reload after a run.";
      current=null;
      $("flux-shell").textContent="";
      link.hidden=true;
      for (const canvas of [chart,disk]) canvas.getContext("2d").clearRect(0,0,canvas.width,canvas.height);
      $("flux-size").textContent="";
      panel.dispatchEvent(new CustomEvent("sample",{detail:null}));
    }
  }

  window.bindFluxDiagnostics = (target,select) => {
    const redraw=()=>{
      $("flux-scale").textContent=scale.selectedOptions[0].text.toLowerCase();
      if (current) drawShells(current);
    };
    const linkScale=()=>{
      const url=new URL(link.href);
      if (scale.value==="expanded") url.searchParams.delete("radius");
      else url.searchParams.set("radius",scale.value);
      link.href=url;
    };
    scale.addEventListener("change",linkScale);
    linkScale();
    scale.addEventListener("change",redraw);
    redraw();
    panel.addEventListener("shell",event=>{
      selected=event.detail;
      redraw();
    });
    function choose(index) {
      if (select) select(index);
      else panel.dispatchEvent(new CustomEvent("shell",{detail:index}));
    }
    chart.onpointerdown=chart.onpointermove=event=>{
      if (!current) return;
      const px=event.offsetX;
      // Shell i spans [r_i, r_(i+1)), even on an irregular grid.
      const next=positions.findIndex(x=>x>px);
      choose(next<0 ? positions.length-1 : Math.max(0,next-1));
    };
    chart.onkeydown=event=>{
      if (!current) return;
      const last=positions.length-1;
      const keys={ArrowLeft:selected-1, ArrowDown:selected-1, ArrowRight:selected+1,
                  ArrowUp:selected+1, Home:0, End:last};
      if (!Object.hasOwn(keys,event.key)) return;
      event.preventDefault();
      choose(Math.max(0,Math.min(last,keys[event.key])));
    };
    const requested=Number(new URLSearchParams(location.search).get("wavelength"));
    const initial=requested || Math.max(Number(input.min),Math.min(6564.61,Number(input.max)));
    const pin=wave=>{
      panel.dispatchEvent(new Event("pick"));
      clearTimeout(timer);
      if (follow) follow.checked=false;
      load(wave);
    };
    const selectLine=window.bindFluxWindow(pin,initial,colors);
    if (spectrum) scheme.addEventListener("change",()=>{
      Object.assign(colors,readColors());
      redraw();
      panel.dispatchEvent(new Event("themechange"));
    });
    if (target) {
      const marker=document.createElement("div");
      marker.className="flux-cursor";
      target.append(marker);
      const mark=()=>{
        marker.hidden=true;
        const axes=target._fullLayout;
        if (!current || !axes?.xaxis) return;
        let x=current.wavelength*(1+(target.__spectrumDisplayRedshift || 0));
        if (target.__spectrumWavelengthMedium==="air") x=window.CmfgenSpectralLines.vacuumToAir(x);
        const pixel=axes.xaxis.d2p(x);
        if (pixel>=0 && pixel<=axes.xaxis._length) {
          marker.style.left=(pixel+axes.xaxis._offset)+"px";
          marker.style.top=axes.yaxis._offset+"px";
          marker.style.height=axes.yaxis._length+"px";
          marker.hidden=false;
        }
      };
      panel.addEventListener("sample",mark);
      target.on("plotly_afterplot",mark);
      const inspect=(event,pin)=>{
        if (!pin && (!follow.checked || event.buttons)) return;
        const {xaxis,yaxis}=target._fullLayout;
        const rect=target.getBoundingClientRect();
        const px=event.clientX-rect.left-xaxis._offset;
        const py=event.clientY-rect.top-yaxis._offset;
        if (px<0 || px>xaxis._length || py<0 || py>yaxis._length) return;
        let x=xaxis.p2d(px);
        if (target.__spectrumWavelengthMedium==="air") x=window.CmfgenSpectralLines.airToVacuum(x);
        const wave=x/(1+(target.__spectrumDisplayRedshift || 0));
        clearTimeout(timer);
        if (pin) follow.checked=false;
        timer=setTimeout(()=>load(wave),pin ? 0 : 55);
      };
      let down;
      target.addEventListener("pointermove",e=>inspect(e,false));
      target.addEventListener("pointerdown",e=>{ down=e; },true);
      // Plotly captures the pointer on a document-level drag layer.
      window.addEventListener("pointerup",e=>{
        if (down && e.button===0 && Math.hypot(e.clientX-down.clientX,e.clientY-down.clientY)<4) inspect(e,true);
        down=null;
      },true);
      target.addEventListener("spectral-line",event=>{
        pin(event.detail);
        selectLine(event.detail);
      });
      if (requested) follow.checked=false;
      follow.onchange=()=>clearTimeout(timer);
    }
    input.onchange=()=>pin(input.valueAsNumber);
    new ResizeObserver(()=>{ if (current) drawShells(current); }).observe(chart);
    load(initial);
  };
})();
