(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const model=JSON.parse($("atmosphere-data").textContent);
  const {fields:f,markers,ions,mdot}=model;
  const portrait=window.StellarPortrait;
  let colours, diskView;
  const showingDisk=()=>layer.value==="portrait" && portrait.disk();
  const r = f.radius, inner = r[0], outer = r.at(-1), last = r.length - 1;
  const star = $("star"), ctx = star.getContext("2d");
  const atmosphere=star.closest(".atmos"), expand=$("atmos-expand");
  function setExpanded(active) {
    atmosphere.classList.toggle("is-expanded",active);
    expand.querySelector("i").className=active ? "fa fa-compress" : "fa fa-expand";
    expand.querySelector("span").textContent=active ? "Exit fullscreen" : "Fullscreen";
    atmosphere.scrollTop=0;
    expand.focus({preventScroll:true});
    if (!active) expand.scrollIntoView({block:"nearest"});
  }
  document.addEventListener("fullscreenchange",()=>{
    setExpanded(document.fullscreenElement===atmosphere);
  });
  expand.onclick=async ()=>{
    if (document.fullscreenElement===atmosphere) {
      await document.exitFullscreen();
    } else if (atmosphere.classList.contains("is-expanded")) {
      setExpanded(false);
    } else {
      try {
        await atmosphere.requestFullscreen();
      } catch {
        // Embedded viewers and some mobile browsers disallow native fullscreen.
        setExpanded(true);
      }
    }
  };
  document.addEventListener("keydown",event=>{
    if (event.key==="Escape" && atmosphere.classList.contains("is-expanded")) expand.click();
  });
  const layer = $("layer"), scale = $("scale"), wind = $("wind");
  const size = 254, cx = 350, cy = 294;
  const specs = {
    temperature: ["Temperature", "K", "#ffba78"],
    velocity: ["Velocity", "km/s", "#63d9fa"],
    mass_density: ["Mass density", "g/cm³", "#bd9bff", true],
    electron_density: ["Electron density", "cm⁻³", "#68e5ce", true],
    clumping_factor: ["Clumping factor", "", "#ffadbf"],
    tau: ["Rosseland τ", "", "#ffd077", true]
  };
  const keys = Object.keys(specs).filter(k => f[k]);
  const normalized = {};
  const format = x => Math.abs(x) >= 1e6 || (x && Math.abs(x) < .001)
    ? x.toExponential(3) : Number(x.toPrecision(5)).toLocaleString("en-US", {maximumSignificantDigits:5});
  const label = k => specs[k][0] + (specs[k][3] ? " (log)" : "");
  for (const k of keys) {
    layer.add(new Option(label(k), k));
    normalize(k);
  }
  function normalize(k) {
    const values = specs[k][3] ? f[k].map(Math.log) : f[k];
    const lo = Math.min(...values), hi = Math.max(...values);
    normalized[k] = values.map(x => hi === lo ? .5 : (x-lo)/(hi-lo));
  }
  $("shell").max = last;
  let spectral;
  const ionOverlay=()=>layer.value==="ions" && $("flux-window")?.open;
  const spectralLayer=()=>layer.value==="contribution" || ionOverlay();
  let grid, selected, base, surface, background, animation, drawWind, frameTime;
  const mix = (a,b,t) => a + (b-a)*t;
  function radial(x) {
    const axis=window.radiusAxis;
    const start=scale.value==="linear" ? inner/outer : scale.value==="log" ? .18 : .29;
    return start+(1-start)*axis.forward(x/inner)/axis.forward(outer/inner);
  }
  function bracket(x) {
    let i = 0, j = last;
    while (j-i > 1) {
      const m = (i+j) >> 1;
      if (grid[m] < x) i = m;
      else j = m;
    }
    return [i, Math.max(0, Math.min(1, (x-grid[i])/(grid[j]-grid[i])))];
  }
  function nearest(x) {
    const [i,t] = bracket(x);
    return i + Math.round(t);
  }

  const {color, palette}=window.AtmosphereRender;
  const element=$("element"), mode=$("ion-mode");
  const inks=["#ffb35f","#45d4e5","#ab88ff","#f57099","#8cdb84","#568bff","#fce475","#eb89ff"];
  const ink=j=>inks[j] || "hsl("+((j*137)%360)+" 80% 65%)";
  function rgb(j) {
    ctx.fillStyle=ink(j);
    return ctx.fillStyle.slice(1).match(/../g).map(v=>parseInt(v,16));
  }
  const combined=()=>mode.value==="dominant" || mode.value==="blend";
  let ion, ionColors;
  function changeElement() {
    ion=ions[element.value];
    mode.replaceChildren(new Option("Fraction blend","blend"),new Option("Dominant ion","dominant"));
    ion.labels.forEach((name,j)=>mode.add(new Option(name+" (log)",j)));
    ionColors=ion.labels.map((_,j)=>rgb(j));
  }
  for (const name of Object.keys(ions).sort()) element.add(new Option(name,name));
  if (element.length) {
    if (ions.He) element.value="He";
    changeElement();
    element.onchange=()=>{ changeElement(); refresh(); };
    mode.onchange=refresh;
  }
  const logFraction=v=>1+Math.log10(Math.max(1e-10,v))/10;
  function ionColor(i,t) {
    const weights=ion.fractions.map(a=>mix(a[i],a[i+1],t));
    if (mode.value==="dominant") return ionColors[weights.indexOf(Math.max(...weights))];
    if (mode.value==="blend") return [0,1,2].map(c=>weights.reduce((v,w,j)=>v+w*ionColors[j][c],0));
    return color(logFraction(weights[mode.value]));
  }
  function drawIons(positions) {
    const panel=$("ion-panel"), box=$("ion-profile");
    panel.hidden=layer.value!=="ions";
    if (panel.hidden) return;
    let paths="", bottom=positions.map(()=>80);
    if (combined()) ion.fractions.forEach((a,j)=>{
      const top=a.map((v,i)=>bottom[i]-80*v);
      const points=arr=>arr.map((y,i)=>positions[i]+","+y);
      paths+='<polygon fill="'+ink(j)+'" points="'+[...points(top),...points(bottom).reverse()].join(" ")+'"/>';
      bottom=top;
    });
    let title="Ion fractions · 100% stacked";
    if (!combined()) {
      title=ion.labels[mode.value]+" fraction · 10⁻¹⁰ to 1";
      const points=ion.fractions[mode.value].map((v,i)=>positions[i]+","+(80-80*logFraction(v))).join(" ");
      paths='<path stroke="#29384e" d="M0 0H300 M0 40H300 M0 80H300"/>'+
        '<polyline fill="none" stroke="'+ink(Number(mode.value))+'" stroke-width="2" points="'+points+'"/>';
    }
    box.innerHTML='<div class="atmos-caption">'+title+'</div>'+
      '<svg viewBox="0 0 300 80" preserveAspectRatio="none">'+paths+
      '<path id="ion-pointer" stroke="white" stroke-width="2" d="M0 0V80"/></svg>';
    box.querySelector("svg").onpointermove=box.querySelector("svg").onpointerdown=e=>{
      const rect=e.currentTarget.getBoundingClientRect();
      select(nearest(mix(base,1,(e.clientX-rect.left)/rect.width)));
    };
    ion.labels.forEach((name,j)=>{
      const row=document.createElement("div");
      row.style.color=ink(j);
      row.textContent=name;
      row.append(document.createElement("output"));
      box.append(row);
    });
  }
  function shellColor(x) {
    const [i,t] = bracket(x);
    const sample = k => mix(normalized[k][i],normalized[k][i+1],t);
    const hot = sample("temperature");
    const dense = normalized.mass_density ? sample("mass_density") :
      normalized.electron_density ? sample("electron_density") : 1-x;
    const opacity = f.tau ? sample("tau") : dense;
    if(layer.value==="portrait") return colours.shell(mix(f.temperature[i],f.temperature[i+1],t),dense,opacity);
    const face=layer.value === "ions" ? ionColor(i,t) : color(sample(layer.value));
    return {face,hot,light:.12+.55*dense+.42*opacity};
  }
  function render(factor) {
    if(showingDisk()) {
      diskView=spectral && portrait.disks([model],[spectral],factor);
      if(diskView) return diskView.canvases[0];
      const blank=document.createElement("canvas");
      blank.width=700*factor;blank.height=600*factor;
      return blank;
    }
    return window.AtmosphereRender.render({factor, shellColor, cut:$("cut").checked,
      skin:layer.value==="portrait"?colours.skin(model):null,
      portrait:layer.value==="portrait", surface, base});
  }
  function windSample(p) {
    const [i,t]=bracket(p);
    const sample=a=>mix(a[i],a[i+1],t);
    const density=f.mass_density;
    return {
      velocity:sample(f.velocity),
      density:density?Math.exp(mix(Math.log(density[i]),Math.log(density[i+1]),t)):null,
      colour:layer.value==="ions"?ionColor(i,t):color(sample(normalized.temperature))
    };
  }
  function line(c,x,y,u,v) {
    c.beginPath(); c.moveTo(x,y); c.lineTo(u,v); c.stroke();
  }
  function arc(c,d,start=0,end=Math.PI*2) {
    c.beginPath(); c.arc(cx,cy,size*d,start,end); c.stroke();
  }
  function annotate(c,d,angle,y,text,ink) {
    const x = cx+size*d*Math.cos(angle), start = cy+size*d*Math.sin(angle);
    const left = x<cx, elbow = left ? 102 : 598;
    c.strokeStyle=ink; c.fillStyle=ink; c.lineWidth=.8;
    c.beginPath(); c.moveTo(x,start); c.lineTo(elbow,y); c.lineTo(left?24:676,y); c.stroke();
    c.beginPath(); c.arc(x,start,3,0,Math.PI*2); c.fill();
    c.textAlign=left?"left":"right";
    const fontSize=c===ctx ? Math.max(7,Math.min(23,9500/star.clientWidth)) : 14;
    c.font="500 "+fontSize+"px system-ui";
    c.fillText(text,left?24:676,y<cy?y-7:y+23,290);
  }
  function overlay(c) {
    if(showingDisk()) return;
    const cut = $("cut").checked;
    if(cut && layer.value==="portrait") portrait.boundaries(c,model,radial);
    if ($("grid").checked) {
      c.strokeStyle="#ffffff55"; c.lineWidth=.6;
      for (const x of grid) arc(c,x,cut ? -.92 : 0,cut ? .65 : Math.PI*2);
    }
    if (wind?.checked) drawWind(c,frameTime,cut);
    if ($("cut").checked) {
      c.strokeStyle="#bdeaff88"; c.lineWidth=.8;
      for (const a of [-.92,.65]) line(c,cx,cy,cx+size*Math.cos(a),cy+size*Math.sin(a));
      c.strokeStyle="#ffcc89"; arc(c,base,-.92,.65);
      c.strokeStyle="#8bbfed77"; arc(c,1,-.92,.65);
    }
    if ($("rings").checked) {
      c.lineWidth=1;
      if (markers.photosphere) {
        c.strokeStyle="#bdfcff"; arc(c,surface);
        annotate(c,surface,-2.36,62,"Photosphere · τ = ⅔ · "+format(markers.photosphere/inner)+" Rᵢₙ","#c5f7ff");
      }
      if (markers.sonic) {
        const sonic=radial(markers.sonic);
        c.strokeStyle="#ffcb82"; c.setLineDash([4,5]); arc(c,sonic); c.setLineDash([]);
        annotate(c,sonic,2.38,541,"Sonic point ≈ "+format(markers.sonic/inner)+" Rᵢₙ","#ffcb82");
      }
      if (spectralLayer() && spectral?.radii) {
        const [low,half,high]=spectral.radii.map(v=>radial(inner*v));
        if ($("flux-window").open && $("flux-window").dataset.region==="formation") {
          c.strokeStyle="#ffe497ad"; c.setLineDash([3,3]);
          arc(c,low); arc(c,high); c.setLineDash([]);
        }
        c.strokeStyle="#ffcc72"; c.lineWidth=2; arc(c,half);
        const tag=layer.value==="ions" ? spectral.wavelength.toFixed(2)+" Å · " : "";
        annotate(c,half,-.6,62,tag+"R50 · "+format(spectral.half)+" Rᵢₙ","#ffcc72");
      } else if (cut) annotate(c,base,-.46,62,"Inner boundary","#ffcd99");
      annotate(c,1,.6,541,"Outer radius · "+format(outer/inner)+" Rᵢₙ","#aac3e7");
    }
    c.strokeStyle="#ffffffa6"; c.lineWidth=1; c.setLineDash([2,4]); arc(c,grid[selected]); c.setLineDash([]);
    c.fillStyle="#fff"; c.beginPath(); c.arc(cx+size*grid[selected],cy,4,0,Math.PI*2); c.fill();
  }
  let plots;
  function drawPlots() {
    plots = keys.slice(0,3);
    if (layer.value==="ions") plots=plots.slice(0,2);
    if (keys.includes(layer.value) && !plots.includes(layer.value)) plots[2] = layer.value;
    const positions = grid.map(x => 300*(x-base)/(1-base));
    drawIons(positions);
    $("plots").replaceChildren();
    for (const k of plots) {
      const row = document.createElement("section"), ink = specs[k][2];
      const points = positions.map((x,i) => x+","+(52-48*normalized[k][i])).join(" ");
      row.style.color=ink;
      row.innerHTML = `<output id="value-${k}"></output>${label(k)}
        <div class="profile-curve">
        <svg viewBox="0 0 300 56" preserveAspectRatio="none" aria-label="${label(k)}">
          <path d="M0 4H300 M0 28H300 M0 52H300" stroke="#29384e"/>
          <polygon points="0,52 ${points} 300,52" fill="${ink}" opacity=".09"/>
          <polyline points="${points}" stroke="${ink}" stroke-width="2" fill="none"/>
        </svg>
        <span id="pointer-${k}" class="profile-pointer"></span>
        </div>
        <div class="profile-axis"><span>1</span><span>${format(midRadius()/inner)}</span><span>${format(outer/inner)}</span></div>`;
      const curve = row.querySelector(".profile-curve");
      curve.onpointermove = curve.onpointerdown = e => {
        const rect = curve.getBoundingClientRect();
        select(nearest(mix(base,1,(e.clientX-rect.left)/rect.width)));
      };
      $("plots").append(row);
    }
  }
  function midRadius() {
    const axis=window.radiusAxis;
    return inner*axis.inverse(.5*axis.forward(outer/inner));
  }
  function select(index) {
    selected=index;
    $("shell").value=index;
    $("flux-map")?.dispatchEvent(new CustomEvent("shell",{detail:index}));
    $("depth").textContent="Depth "+f.depth[index]+" / "+r.length;
    $("radius").innerHTML=format(r[index]/inner)+" Rᵢₙ <small> · "+format(r[index]*1e10)+" cm</small>";
    if (layer.value==="ions") {
      $("ion-pointer").setAttribute("transform","translate("+300*(grid[index]-base)/(1-base)+" 0)");
      $("ion-profile").querySelectorAll("output").forEach((out,j)=>{
        out.textContent=format(ion.fractions[j][index]*100)+"%";
      });
    }
    $("details").replaceChildren();
    for (const k of keys) {
      const value = format(f[k][index])+" "+specs[k][1];
      if (plots.includes(k)) {
        $("value-"+k).textContent=value;
        const pointer=$("pointer-"+k);
        pointer.style.left=100*(grid[index]-base)/(1-base)+"%";
        pointer.style.setProperty("--point-y",100*(52-48*normalized[k][index])/56+"%");
      } else {
        const row=document.createElement("div");
        row.innerHTML="<span>"+value+"</span>"+specs[k][0];
        $("details").append(row);
      }
    }
    paint();
  }
  function paint(time=performance.now()) {
    cancelAnimationFrame(animation);
    ctx.clearRect(0,0,star.width,star.height);
    ctx.drawImage(background,0,0);
    ctx.save(); ctx.scale(2,2);
    frameTime=time;
    overlay(ctx);
    ctx.restore();
    if (wind?.checked && !showingDisk()) animation=requestAnimationFrame(paint);
  }
  function range(k) {
    return k==="ions" ? [1e-10,1] : [Math.min(...f[k]), Math.max(...f[k])];
  }
  function refresh() {
    portrait.controls(layer.value==="portrait",$("cut").checked);
    colours=portrait.scales([model]);
    for(const control of [$("cut"),$("rings"),$("grid")]) control.disabled=showingDisk();
    if(wind) wind.disabled=showingDisk() || !windAvailable;
    grid=r.map(radial);
    base=grid[0];
    surface=markers.photosphere ? radial(markers.photosphere) : base;
    if(wind && !showingDisk()) drawWind=window.AtmosphereWind.stream(mdot,surface,1,windSample);
    background=render(2);
    const k=layer.value;
    if (k==="ions" && combined()) {
      $("legend").replaceChildren();
      ion.labels.forEach((name,j)=>{
        const tag=document.createElement("span");
        tag.textContent="● "+name;
        tag.style.color=ink(j);
        $("legend").append(tag);
      });
    } else if (k==="portrait") {
      $("legend").textContent=showingDisk()?diskView?.label || "Select a valid wavelength in Flux by radius":colours.legend();
    } else {
      const stops=palette.map(c=>"rgb("+c.join(",")+")").join(",");
      const [min,max]=range(k);
      const caption=k==="ions" ? ion.labels[mode.value]+" fraction (log)" : label(k)+" "+specs[k][1];
      $("legend").innerHTML=caption+" &nbsp; "+format(min)+
        '<i style="background:linear-gradient(to right,'+stops+')"></i>'+format(max);
    }
    drawPlots();
    select(selected ?? nearest(surface));
  }
  star.onpointermove = star.onpointerdown = e => {
    if(showingDisk()) return;
    const box=star.getBoundingClientRect();
    const d=Math.hypot((e.clientX-box.left)*700/box.width-cx,(e.clientY-box.top)*600/box.height-cy)/size;
    if (d<=1.02) select(nearest(d));
  };
  $("shell").oninput=e=>select(Number(e.target.value));
  for (const control of [scale,layer,$("cut")]) control.onchange=refresh;
  $("grid").onchange=$("rings").onchange=()=>paint();
  if (wind) {
    window.AtmosphereWind.initialize(wind,[{fields:f,mdot}]);
    wind.onchange=()=>paint();
  }
  const windAvailable=wind && !wind.disabled;
  portrait.bind([model],refresh);
  $("export").onclick=()=>{
    const canvas=render(4), pen=canvas.getContext("2d");
    overlay(pen);
    pen.fillStyle="#d0e4ff"; pen.textAlign="center"; pen.font="14px system-ui";
    if (layer.value==="ions" && combined()) {
      ion.labels.forEach((name,j)=>{
        pen.fillStyle=ink(j);
        pen.fillText(name,350+(j-(ion.labels.length-1)/2)*Math.min(72,640/ion.labels.length),26);
      });
    } else if (layer.value !== "portrait") {
      const k=layer.value, bar=pen.createLinearGradient(285,0,415,0);
      palette.forEach((rgb,i)=>bar.addColorStop(i/(palette.length-1),"rgb("+rgb.join(",")+")"));
      pen.fillStyle=bar;
      pen.fillRect(285,18,130,7);
      pen.fillStyle="#d0e4ff";
      const [min,max]=range(k);
      pen.textAlign="right"; pen.fillText(format(min),275,26);
      pen.textAlign="left"; pen.fillText(format(max)+" "+(specs[k]?.[1] || ""),425,26);
      pen.textAlign="center";
    }
    pen.fillStyle="#d0e4ff";
    if(showingDisk()) pen.fillText($("legend").textContent,350,582,664);
    else pen.fillText(document.title+"   ·   "+layer.selectedOptions[0].text+"   ·   "+
      (layer.value==="ions" ? element.value+" · "+mode.selectedOptions[0].text+" · " : "")+
      scale.selectedOptions[0].text+" radius   ·   "+format(r[selected]/inner)+" Rᵢₙ",350,582,664);
    canvas.toBlob(blob=>{
      const a=document.createElement("a");
      a.href=URL.createObjectURL(blob); a.download="atmosphere.png"; a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),10000);
    });
  };
  refresh();
  if ($("flux-map")) {
    const button=$("flux-show");
    let activate=new URLSearchParams(location.search).has("wavelength");
    $("flux-map").addEventListener("region",()=>paint());
    $("flux-map").addEventListener("pick",()=>{ activate=true; });
    button.disabled=true;
    button.onclick=()=>{
      layer.value="contribution";
      refresh();
    };
    $("flux-map").addEventListener("sample",event=>{
      const data=spectral=event.detail;
      button.disabled=!data;
      if (!data) {
        if (layer.value==="contribution") layer.value="portrait";
        if (f.contribution) {
          keys.splice(keys.indexOf("contribution"),1);
          layer.querySelector('[value="contribution"]').remove();
          delete f.contribution;
        }
      } else {
        if (!f.contribution) {
          keys.push("contribution");
          layer.add(new Option("Shell flux","contribution"));
        }
        specs.contribution=["Shell flux","%","#62d6e8"];
        f.contribution=data.percent;
        normalize("contribution");
        layer.querySelector('[value="contribution"]').textContent="Flux at "+data.wavelength.toFixed(2)+" Å";
        if (activate && !ionOverlay() && !showingDisk()) layer.value="contribution";
        if (spectralLayer() && data.radii) selected=nearest(radial(inner*data.half));
      }
      activate=false;
      refresh();
    });
    window.bindFluxDiagnostics(null,select);
  }
  window.addEventListener("resize",()=>paint());
})();
