(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const panel = $("flux-map"), input = $("flux-wave"), follow = $("flux-track");
  const link = $("flux-link"), chart = $("flux-chart"), disk = $("flux-disk");
  const fmt = (x, digits=5) => Number(x.toPrecision(digits)).toString();
  const expanded = x => Math.log1p(1000 * (x - 1));
  let pending, timer, current;

  function drawShells(data) {
    const canvas = chart.getContext("2d");
    const width = chart.clientWidth || 460;
    chart.width = width*2;
    chart.height = 200;
    canvas.scale(2,2);
    const r = data.radius, y = data.percent;
    const high = Math.max(0,...y), low = Math.min(0,...y);
    const x = value => 40 + (width-48)*expanded(value)/expanded(r.at(-1));
    const height = v => 74 - 64*(v-low)/(high-low || 1);
    canvas.font = "11px system-ui";
    canvas.fillStyle = "#b4c6df";
    canvas.textAlign = "right";
    canvas.fillText(fmt(high,3)+"%",36,14);
    canvas.fillText(fmt(low,2)+"%",36,76);
    canvas.fillText(fmt(r.at(-1),4)+" Rᵢₙ",width-6,94);
    canvas.textAlign = "left";
    canvas.fillText("1",40,94);
    canvas.fillStyle = "#384e68";
    canvas.fillRect(40,height(0),width-48,1);
    // Each dFR record contains contributions already integrated across each shell.
    for (let i=0; i<r.length; i++) {
      const left = x(r[i]);
      const right = i+1<r.length ? x(r[i+1]) : left;
      canvas.fillStyle=y[i]<0 ? "#ffae85" : "#62d6e8";
      canvas.fillRect(left,height(0),Math.max(1,right-left-.6),height(y[i])-height(0));
    }
    const half = x(data.half);
    canvas.fillStyle="#ffcb82";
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
    let sum=0;
    data.half=data.radius[data.radius.length-1];
    for (let i=data.radius.length-1; i>=0; i--) {
      const next=sum+data.percent[i];
      if (next>=50) {
        const outer=data.radius[Math.min(i+1,data.radius.length-1)];
        data.half=outer+(data.radius[i]-outer)*(50-sum)/(next-sum);
        break;
      }
      sum=next;
    }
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
      link.hidden=true;
      for (const canvas of [chart,disk]) canvas.getContext("2d").clearRect(0,0,canvas.width,canvas.height);
      $("flux-size").textContent="";
      panel.dispatchEvent(new CustomEvent("sample",{detail:null}));
    }
  }

  window.bindFluxDiagnostics = target => {
    const requested=Number(new URLSearchParams(location.search).get("wavelength"));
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
        clearTimeout(timer);
        follow.checked=false;
        load(event.detail);
      });
      if (requested) follow.checked=false;
      follow.onchange=()=>clearTimeout(timer);
    }
    input.onchange=()=>{
      clearTimeout(timer);
      if (follow) follow.checked=false;
      load(input.valueAsNumber);
    };
    window.addEventListener("resize",()=>{ if (current) drawShells(current); });
    load(requested || Math.max(Number(input.min),Math.min(6564.61,Number(input.max))));
  };
})();
