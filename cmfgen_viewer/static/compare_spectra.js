window.ComparisonPlots=(()=>{
  "use strict";
  const {axis,extent,value}=window.ComparisonMath;
  const $=id=>document.getElementById(id);
  const inks=["#66ddec","#ffb979","#c49dff","#8cdb84","#ff90c6","#f6e67e"];
  const ink=i=>inks[i] || "hsl("+((i*137)%360)+" 76% 74%)";
  function fmt(n,d=5) {
    if(!Number.isFinite(n)) return "—";
    if(Math.abs(n)>=1e6 || (n!==0 && Math.abs(n)<.001)) return n.toExponential(d-1).replace("e+","e");
    return Number(n.toPrecision(d)).toString();
  }
  const clamp=x=>Math.max(0,Math.min(1,x));
  const pad=64;
  function surface(canvas) {
    const w=canvas.clientWidth,h=canvas.clientHeight;
    if(canvas.width!==2*w || canvas.height!==2*h) {
      canvas.width=2*w; canvas.height=2*h;
    }
    const c=canvas.getContext("2d");
    c.setTransform(2,0,0,2,0,0);
    c.clearRect(0,0,w,h);
    c.font="11px system-ui";
    return {c,w,h};
  }
  function text(c,s,x,y,align="right") {
    c.fillStyle="#a9bdd6"; c.textAlign=align; c.fillText(s,x,y,x===pad-6?pad-9:undefined);
  }
  function path(c,x,y,stroke,width=1.5) {
    let move=true;
    c.strokeStyle=stroke; c.lineWidth=width; c.beginPath();
    for(let i=0;i<x.length;i++) {
      if(!Number.isFinite(y[i])) {move=true;continue;}
      if(move) c.moveTo(x[i],y[i]); else c.lineTo(x[i],y[i]);
      move=false;
    }
    c.stroke();
  }
  function position(canvas,event) {
    const rect=canvas.getBoundingClientRect();
    return clamp((event.clientX-rect.left-pad)/(rect.width-pad-9));
  }
  // All series use the same sample grid. Gaps remain unpainted.
  function plot(canvas,x,series,scale,cursor,{log=false,logX=false,shade=false,delta=null}={}) {
    const {c,w,h}=surface(canvas);
    const X=v=>pad+(w-pad-9)*scale.pos(v), points=x.map(X);
    const top=9, bottom=h-20, end=delta?top+(bottom-top)*.62:bottom;
    const [low,high]=extent(series);
    const transform=log?Math.log: v=>v;
    const Y=v=>v==null?null:high===low?(end+top)/2:
      end-(end-top)*(transform(v)-transform(low))/(transform(high)-transform(low));
    const ys=series.map(a=>a.map(Y));
    c.fillStyle="#142037"; c.fillRect(pad,top,w-pad-9,end-top);
    text(c,fmt(high,4),pad-6,top+4);
    if(high!==low) text(c,fmt(low,4),pad-6,end+2);
    if(shade) {
      c.fillStyle="#a3bfef25";
      for(let i=1;i<x.length;i++) {
        const [a,b]=ys;
        if([a[i-1],a[i],b[i-1],b[i]].some(v=>v==null)) continue;
        c.beginPath(); c.moveTo(points[i-1],a[i-1]); c.lineTo(points[i],a[i]);
        c.lineTo(points[i],b[i]); c.lineTo(points[i-1],b[i-1]); c.fill();
      }
    }
    ys.forEach((y,i)=>path(c,points,y,ink(i)));
    if(delta) {
      const [a,b]=extent([delta]), peak=Math.max(Math.abs(a),Math.abs(b));
      const zero=(end+bottom+5)/2;
      c.fillStyle="#485d78"; c.fillRect(pad,zero,w-pad-9,1);
      text(c,"±"+fmt(peak,3),pad-6,zero+4);
      path(c,points,delta.map(v=>v==null?null:zero-(bottom-zero)*v/(peak||1)),"#c49dff",1.3);
    }
    for(const t of [0,.5,1]) text(c,fmt(scale.at(t),6),pad+t*(w-pad-9),h-4,t===0?"left":t===1?"right":"center");
    if(cursor!=null) {
      const px=X(cursor);
      c.fillStyle="#ffffff99"; c.fillRect(px,top,1,bottom-top);
      series.forEach((a,i)=>{
        const y=Y(value(x,a,cursor,log,logX));
        if(y!=null) {
          c.fillStyle=ink(i); c.beginPath(); c.arc(px,y,2.7,0,2*Math.PI); c.fill();
        }
      });
    }
  }

  function spectra(pair, geometry, highlight) {
    const section=$("pair-spectra");
    if(!section) return ()=>{};
    const centre=$("centre"), span=$("span"), track=$("track"), reference=$("reference");
    const spectrum=$("pair-spectrum"), slider=$("sample"), unit=$("flux-unit");
    const maps=[...$("heatmaps").querySelectorAll("canvas")];
    let request, data, selected, waveAxis, mapAxis, lastRadius, frame, lastWave, bin;
    function inspect(index) {
      if(!data) return;
      selected=index;
      const {x,curves,formation:f}=data, wave=x[index];
      slider.value=index;
      lastWave=wave;
      plot(spectrum,x,curves.slice(0,2),waveAxis,wave,{delta:curves[2]});
      $("spectral-value").textContent=fmt(wave,8)+" Å · A "+fmt(curves[0][index])+
        " · B "+fmt(curves[1][index])+" · B − A "+fmt(curves[2][index]);
      if(!f) {highlight(null,wave);return;}
      const j=Math.round(clamp(mapAxis.pos(wave))*(f.waves.length-1));
      const {edges}=f, scale=geometry().axis;
      const values=f.maps.map(m=>m.share[j].map((v,i)=>i>=m.start && i<m.stop?v:null));
      const readout=$("bin-value");
      if(bin==null) readout.textContent="Move over a map or the radial plot to inspect a bin.";
      else {
        const [a,b]=values.map(row=>row[bin]);
        readout.textContent=fmt(f.waves[j],8)+" Å · "+geometry().label+" "+fmt(edges[bin],7)+" – "+
          fmt(edges[bin+1],7)+" · A "+fmt(a)+"% · B "+fmt(b)+"% · B − A "+
          fmt(window.ComparisonMath.difference(a,b,"absolute"))+" percentage points";
      }
      for(const canvas of maps) {
        const row=canvas.parentElement.style;
        if(bin==null) row.removeProperty("--row");
        else row.setProperty("--row",(20+(canvas.clientHeight-30)*scale.pos((edges[bin]+edges[bin+1])/2))+"px");
      }
      const bins=edges.slice(1).flatMap((v,i)=>[edges[i],v]);
      plot($("shares"),bins,values.map(row=>row.flatMap(v=>[v,v])),scale,null);
      const radii=f.maps.map((m,i)=>m.bounds.map(b=>b?b[1]*geometry().inner[i]:null));
      const available=radii.some(row=>row.some(v=>v!=null));
      $("half-light").hidden=!available;
      $("half-label").textContent=available?"Half-flux radius ("+geometry().label+") vs vacuum wavelength (Å)":
        "Half-flux radii unavailable for signed contributions.";
      if(available) plot($("half-light"),f.waves,radii,mapAxis,f.waves[j]);
      $("formation-value").textContent="Bin shares (%) · "+fmt(f.waves[j],8)+" Å · R50 in "+geometry().label+
        " · A "+fmt(radii[0][j])+" · B "+fmt(radii[1][j]);
      highlight(f.maps.map(m=>m.bounds[j]),wave);
      maps.forEach(canvas=>canvas.parentElement.style.setProperty("--cursor",(pad+mapAxis.pos(f.waves[j])*(canvas.clientWidth-pad-9))+"px"));
    }
    function heatmaps(f) {
      mapAxis=axis(f.waves[0],f.waves.at(-1));
      const {axis:scale,label}=geometry();
      const [a,b]=f.maps;
      const delta=a.share.map((row,i)=>row.map((v,j)=>j>=Math.max(a.start,b.start) &&
        j<Math.min(a.stop,b.stop)?b.share[i][j]-v:null));
      const maximum=Math.max(...extent(a.share.concat(b.share)).map(Math.abs));
      const diffMax=extent(delta).reduce((p,v)=>Number.isFinite(v)?Math.max(p,Math.abs(v)):p,0);
      $("map-key").textContent="Radius in "+label+" · common scale ±"+fmt(maximum,4)+
        "% per bin · "+f.waves.length+" wavelengths · B − A ±"+fmt(diffMax,4)+" percentage points · cyan positive, coral negative · asinh scale · blank outside coverage";
      maps.forEach((canvas,k)=>{
        const {c,w,h}=surface(canvas);
        const rows=k===2?delta:f.maps[k].share;
        const peak=(k===2?diffMax:maximum)||1;
        const y=r=>h-20-scale.pos(r)*(h-30);
        const x=i=>pad+i*(w-pad-9)/(rows.length-1);
        rows.forEach((row,i)=>row.forEach((v,j)=>{
          if(v==null || (k!==2 && (j<f.maps[k].start || j>=f.maps[k].stop))) return;
          const t=Math.asinh(100*Math.abs(v)/peak)/Math.asinh(100);
          c.fillStyle=v<0 ? "rgb("+(18+235*t)+","+(30+90*t)+","+(52+46*t)+")":
            "rgb("+(18+55*t)+","+(30+195*t)+","+(52+186*t)+")";
          const start=x(Math.max(0,i-.5));
          c.fillRect(start,y(f.edges[j+1]),x(Math.min(rows.length-1,i+.5))-start+.25,y(f.edges[j])-y(f.edges[j+1])+.25);
        }));
        for(const t of [0,.25,.5,.75,1]) text(c,fmt(scale.at(t),4),pad-6,y(scale.at(t))+3);
        text(c,fmt(f.waves[0],6)+" Å",pad,h-4,"left");
        text(c,fmt(f.waves.at(-1),6)+" Å",w-8,h-4);
        if(k<2) path(c,rows.map((_,i)=>x(i)),f.maps[k].bounds.map(b=>b?y(b[1]*geometry().inner[k]):null),"#ffcb71",2);
      });
    }
    function redraw() {
      if(!data) return;
      if(data.formation) heatmaps(data.formation);
      inspect(selected);
    }
    function nearest(wave) {
      const x=data.x;
      const [i,t]=window.ComparisonMath.bracket(x,Math.min(x.at(-1),Math.max(x[0],wave)));
      return i+Math.round(t);
    }
    function pick(wave) {
      cancelAnimationFrame(frame);
      frame=requestAnimationFrame(()=>{if(data) inspect(nearest(wave));});
    }
    function chooseBin(t) {
      const edges=data.formation.edges;
      const r=geometry().axis.at(clamp(t));
      bin=window.ComparisonMath.bracket(edges,r)?.[0];
    }
    const shares=$("shares");
    shares.onpointermove=shares.onpointerdown=e=>{
      if(!data?.formation) return;
      chooseBin(position(shares,e));
      inspect(selected);
    };
    for(const canvas of [spectrum,...maps,$("half-light")]) {
      const move=e=>{
        if(!data) return;
        const scale=canvas===spectrum?waveAxis:mapAxis;
        if(maps.includes(canvas) && data.formation) {
          const rect=canvas.getBoundingClientRect();
          chooseBin((rect.bottom-e.clientY-20)/(rect.height-30));
        }
        pick(scale.at(position(canvas,e)));
      };
      canvas.onpointermove=e=>{if(track.checked) move(e);};
      canvas.onclick=e=>{track.checked=false;move(e);};
    }
    slider.oninput=()=>{track.checked=false;inspect(Number(slider.value));};
    async function load(keepSample=false) {
      request?.abort();
      const controller=request=new AbortController();
      const radius=lastRadius=geometry().radius;
      const params=new URLSearchParams({centre:centre.value,speed:span.value,mode:unit.value,radius});
      for(const m of pair) {
        params.append("model",m.path); params.append("revision",m.revision||"");
      }
      $("spectrum-note").textContent="Aligning spectra…";
      $("recentre").disabled=true;
      $("spectral-content").hidden=true;
      data=null; bin=null; highlight(null);
      try {
        const response=await fetch(section.dataset.url+"?"+params,{signal:controller.signal});
        const result=await response.json();
        if(controller.signal.aborted) return;
        if(!response.ok) throw new Error(result.error);
        data=result;
        const {x,formation:f}=data;
        const shifted=data.centre!==Number(centre.value);
        centre.value=fmt(data.centre,10);
        reference.value=String(data.centre);
        if(reference.selectedIndex<0) reference.value="";
        waveAxis=axis(x[0],x.at(-1));
        selected=nearest(keepSample && lastWave!=null?lastWave:data.centre);
        slider.max=x.length-1;
        $("spectrum-note").textContent=(shifted?"Requested line outside overlap. Showing its midpoint. ":"")+
          "A "+data.names[0]+" · B "+data.names[1]+" · "+x.length+" of "+data.native+
          " shared samples · lavender residual B − A · hover to inspect, click to pin";
        $("spectral-content").hidden=false;
        $("recentre").disabled=false;
        $("formations").hidden=!f;
        $("map-status").textContent=f?"":data.warning || (span.value==="0"?
          "Choose a velocity span to inspect formation regions.":"Formation maps need matching flux diagnostics for both spectra.");
        redraw();
      } catch(error) {
        if(!controller.signal.aborted) $("spectrum-note").textContent=error.message || "Unable to compare spectra.";
      }
    }
    function focus(v) {
      centre.value=v;
      if(span.value==="0") span.value="1200";
      load();
    }
    reference.onchange=()=>{if(reference.value) focus(reference.value);};
    centre.onchange=()=>{if(centre.checkValidity() && centre.value) focus(centre.value);};
    $("recentre").onclick=()=>{if(data) focus(data.x[selected]);};
    span.onchange=unit.onchange=()=>load(true);
    new ResizeObserver(redraw).observe(spectrum);
    load();
    return ()=>{if(geometry().radius!==lastRadius) load(true);else redraw();};
  }
  return {plot,position,ink,fmt,clamp,spectra};
})();
