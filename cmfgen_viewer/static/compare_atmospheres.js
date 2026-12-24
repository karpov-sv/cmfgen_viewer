(()=>{
  "use strict";
  const $=id=>document.getElementById(id);
  $("swap").onclick=()=>{
    const a=$("model-0"),b=$("model-1");
    [a.value,b.value]=[b.value,a.value];
    if(a.value && b.value) a.form.requestSubmit();
  };
  $("expand-pair").onclick=()=>{
    const active=$("pair").classList.toggle("expanded");
    document.querySelector(".pair-form [name=expanded]").disabled=!active;
    const url=new URL(location.href);
    if(active) url.searchParams.set("expanded","1");
    else url.searchParams.delete("expanded");
    history.replaceState(history.state,"",url);
    $("expand-pair").textContent=active?"Exit full page":"Full page";
  };
  document.addEventListener("keydown",e=>{
    if(e.key==="Escape" && $("pair").classList.contains("expanded")) $("expand-pair").click();
  });
  if(!$("pair-data")) return;
  const models=JSON.parse($("pair-data").textContent), pair=models.slice(0,2);
  const {value,difference,extent,monotonic,axis}=window.ComparisonMath;
  const {plot,position,ink,fmt,clamp,spectra}=window.ComparisonPlots;
  const {render,color,palette,cx,cy,size}=window.AtmosphereRender;
  const field=$("field"),coord=$("coordinate"),display=$("display"),mode=$("difference");
  const element=$("species"),stage=$("stage"),slider=$("position"),canvas=$("pair-star");
  const ctx=canvas.getContext("2d");
  const surfaceTools=window.StellarPortrait;
  const showingDisk=()=>field.value==="portrait" && surfaceTools.disk();
  let selectedWave, diskRequest, diskTimer, diskWave, diskData, diskCanvas;
  function showDisks(wave) {
    clearTimeout(diskTimer);
    diskRequest?.abort();
    const label=$("colour-key");
    cancelAnimationFrame(animation);
    function clearDisk() {
      backgrounds=null;
      ctx.setTransform(1,0,0,1,0,0);
      ctx.clearRect(0,0,canvas.width,canvas.height);
      const preview=$("formation-stars");
      if(preview) preview.getContext("2d").clearRect(0,0,preview.width,preview.height);
    }
    if(!wave || !diskData || !backgrounds || backgrounds[0]!==diskCanvas) clearDisk();
    label.textContent=wave?"Loading intensity profiles…":"Select a wavelength in Spectrum comparison";
    if(!wave) return;
    function draw(samples) {
      const result=surfaceTools.disks(pair,samples,1.5);
      if(!result) {clearDisk();label.textContent="No positive intensity at this wavelength";return;}
      label.textContent=result.label;
      backgrounds=result.canvases;
      diskCanvas=backgrounds[0];
      paint();
    }
    if(diskWave===wave && diskData) return draw(diskData);
    diskTimer=setTimeout(async()=>{
      const controller=diskRequest=new AbortController();
      try {
        const samples=await Promise.all(pair.map(async m=>{
          const query=new URLSearchParams({wavelength:wave,revision:m.revision});
          const response=await fetch(m.sample_url+"?"+query,{signal:controller.signal});
          if(!response.ok) throw new Error();
          return response.json();
        }));
        if(controller.signal.aborted || !showingDisk()) return;
        diskWave=wave;
        diskData=samples;
        draw(samples);
      } catch {
        if(!controller.signal.aborted) {
          clearDisk();
          label.textContent="Intensity unavailable. Check diagnostic coverage or reload.";
        }
      }
    },80);
  }
  const spec={
    temperature:["Temperature","K"],velocity:["Velocity","km/s"],
    mass_density:["Mass density","g/cm³",true],electron_density:["Electron density","cm⁻³",true],
    clumping_factor:["Clumping factor",""],tau:["Rosseland τ","",true]
  };
  const shared=Object.keys(spec).filter(k=>models.every(m=>m.fields[k]));
  const portraitOption=new Option("Portrait","portrait");
  field.add(portraitOption);
  shared.forEach(k=>field.add(new Option(spec[k][0],k)));
  const axes={inner:"R / Rᵢₙ",photo:"R / Rphot",solar:"R / R☉",tau:"Rosseland τ",velocity:"v (km/s)",wind:"v / v∞"};
  for(const [key,name] of Object.entries(axes)) {
    if(key==="photo" && !models.every(m=>m.markers.photosphere)) continue;
    if(key==="tau" && !models.every(m=>m.fields.tau && monotonic(m.fields.tau))) continue;
    if(["velocity","wind"].includes(key) && !models.every(m=>m.fields.velocity && monotonic(m.fields.velocity))) continue;
    if(key==="wind" && !models.every(m=>m.vinf>0)) continue;
    coord.add(new Option(name,key));
  }
  function stages(name) {
    return models[0].ions[name].labels.filter(label=>models.every(m=>m.ions[name]?.labels.includes(label)));
  }
  for(const name of Object.keys(models[0].ions).sort()) {
    if(stages(name).length) element.add(new Option(name,name));
  }
  function resetStages() {
    stage.replaceChildren(...stages(element.value).map(label=>new Option(label,label)));
    if(element.value==="He" && stages("He").includes("He II")) stage.value="He II";
  }
  if(element.length) {
    field.add(new Option("Ionization","ion"));
    if(stagesAvailable("He")) element.value="He";
    resetStages();
  }
  function stagesAvailable(name) {return Array.from(element.options).some(o=>o.value===name);}
  const knownRates=pair.every(m=>m.mdot!=null);
  window.AtmosphereWind.initialize($("wind"),pair);
  const windAvailable=!$("wind").disabled;
  $("profile-key").replaceChildren(...models.map((m,i)=>{
    const label=document.createElement("span");
    label.style.color=ink(i); label.textContent="● "+(i<2?"AB"[i]:m.path);
    return label;
  }));
  function unit(m,k) {
    if(k==="photo") return m.markers.photosphere;
    if(k==="solar") return 6.957;
    return m.fields.radius[0];
  }
  function scaleFor(lo,hi) {
    const {forward,inverse}=window.radiusAxis;
    return axis(lo,hi,r=>forward(r/lo),t=>lo*inverse(t));
  }
  function geometry() {
    const k=coord.value;
    const radius=["inner","solar","photo"].includes(k)?k:"inner";
    models.forEach(m=>{
      m.unit=unit(m,radius);
      m.r=m.fields.radius.map(v=>v/m.unit);
      m.x=k==="wind"?m.fields.velocity.map(v=>v/m.vinf):
        k==="tau" || k==="velocity" ? m.fields[k] : m.r;
    });
    const [lo,hi]=extent(pair.map(m=>m.r));
    const radial=scaleFor(lo,hi);
    const start=$("scale").value==="linear" ? lo/hi : $("scale").value==="log" ? .18 : .29;
    const [x0,x1]=extent(models.map(m=>m.x));
    const profiles=k==="tau"?axis(x1,x0,Math.log,Math.exp):
      k==="velocity" || k==="wind"?axis(x0,x1):scaleFor(x0,x1);
    return {radius,label:axes[radius],axis:radial,profiles,inner:pair.map(m=>m.r[0]),
      pos:v=>start+(1-start)*radial.pos(v),at:p=>radial.at((p-start)/(1-start))};
  }
  let geo, profiles, backgrounds, cut, selected, ticks, animation, bounds;
  const isDelta=()=>display.value==="delta";
  const delta=(a,b)=>difference(a,b,mode.value);
  const deltaLabel=()=>({absolute:"B − A",relative:"Δ %",ratio:"log₁₀(B/A)"})[mode.value];
  function series(m,k) {
    if(k!=="ion") return m.fields[k];
    const ion=m.ions[element.value];
    return ion.fractions[ion.labels.indexOf(stage.value)];
  }
  function describe(k) {
    if(k==="ion") return [stage.value,"fraction",false];
    return spec[k];
  }
  function interpolate(m,y,v,log=false) {
    return value(m.x,y,v,log,coord.value==="tau");
  }
  function buildProfiles() {
    const list=field.value==="portrait"?shared:[field.value,...shared.filter(k=>k!==field.value)];
    const all=[...new Set(models.flatMap(m=>m.x))].sort((a,b)=>a-b);
    $("pair-plots").replaceChildren();
    profiles=list.map(k=>{
      const [name,units,log]=describe(k);
      const curves=models.map(m=>all.map(v=>interpolate(m,series(m,k),v,log)));
      const diffs=all.map((v,j)=>delta(curves[0][j],curves[1][j]));
      const row=document.createElement("section"),title=document.createElement("h3");
      title.textContent=name+(units?" · "+units:"")+(log?" · log":"");
      const graph=document.createElement("canvas"),read=document.createElement("output");
      graph.setAttribute("aria-label",title.textContent);
      graph.onpointermove=graph.onpointerdown=e=>select(geo.profiles.at(position(graph,e)));
      row.append(title,read,graph);
      $("pair-plots").append(row);
      return {k,all,curves,diffs,graph,read,log};
    });
  }
  function select(v) {
    if(!Number.isFinite(v)) return;
    selected=v;
    slider.value=1000*clamp(geo.profiles.pos(v));
    ticks=pair.map(m=>interpolate(m,m.r,v));
    $("pair-position").textContent=axes[coord.value]+" · "+fmt(v,6)+"   /   "+deltaLabel();
    profiles.forEach(({k,all,curves,diffs,graph,read,log})=>{
      const [a,b]=pair.map(m=>interpolate(m,series(m,k),v,log));
      read.textContent="A "+fmt(a)+"   ·   B "+fmt(b)+"   ·   "+deltaLabel()+" "+fmt(delta(a,b));
      plot(graph,all,curves,geo.profiles,v,{log,logX:coord.value==="tau",shade:$("shade").checked,delta:$("residual").checked?diffs:null});
    });
    paint();
  }

  function divergent(t) {
    const end=t<0?[68,161,255]:[255,117,69];
    return [31,36,55].map((x,i)=>x+Math.min(1,Math.abs(t))*(end[i]-x));
  }
  function rgb(c) {return "rgb("+c.join(",")+")";}
  // Use one range for both stars, including the illustrative portrait.
  function relative(key) {
    if(!pair.every(m=>m.fields[key])) return null;
    const [lo,hi]=extent(pair.map(m=>m.fields[key]));
    if(hi===lo) return ()=>.5;
    const log=spec[key][2], transform=log?Math.log:v=>v;
    const start=transform(lo), span=transform(hi)-start;
    return (m,r)=>clamp((transform(value(m.r,m.fields[key],r,log))-start)/span);
  }
  function prepareStars() {
    const portrait=field.value==="portrait", rings=isDelta();
    const k=portrait?"temperature":field.value,[name,units,log]=describe(k);
    cut=$("slice").checked && !rings && !showingDisk();
    surfaceTools.controls(portrait,cut);
    $("slice").disabled=rings || showingDisk();
    $("wind").disabled=rings || showingDisk() || !windAvailable;
    clearTimeout(diskTimer);
    diskRequest?.abort();
    pair.forEach(m=>m.zoom=1);
    $("radii").hidden=showingDisk();
    if(showingDisk()) {
      $("domain").textContent="IP_DATA · nearest native sample per model · choose a wavelength below";
      showDisks(selectedWave);
      return;
    }
    const colours=surfaceTools.scales(pair);
    const accent=portrait && cut && $("accent").checked;
    if(portrait && surfaceTools.physical()) {
      const sizes=pair.map(m=>m.rphot/geo.pos(m.markers.photosphere/m.unit));
      pair.forEach((m,i)=>m.zoom=sizes[i]/Math.max(...sizes));
    }
    const points=[...pair[0].r,...pair[1].r];
    const transform=v=>log?Math.log(v):v;
    const at=(m,r)=>value(m.r,series(m,k),r,log);
    const [low,high]=extent(pair.map(m=>series(m,k)));
    const temperature=relative("temperature");
    const density=relative("mass_density") || relative("electron_density");
    const opacity=relative("tau");
    const changes=points.map(v=>delta(at(pair[0],v),at(pair[1],v)));
    const valid=changes.filter(Number.isFinite);
    const peak=Math.max(0,...valid.map(Math.abs));
    const stops=rings?[-1,0,1].map(divergent):palette;
    const key=$("colour-key"),bar=document.createElement("i");
    bar.style.background="linear-gradient(to right,"+stops.map(rgb).join(",")+")";
    if(portrait) key.textContent=colours.legend()+
      (accent?" · Orange hotter, blue cooler than the other model":"");
    else key.replaceChildren(name+" · "+(rings?deltaLabel():log?"log":"linear")+"   "+fmt(rings?-peak:low),bar,
      fmt(rings?peak:high)+" "+(rings && mode.value!=="absolute"?"":units));
    const radialNotes=pair.map((m,i)=>{
      const span=document.createElement("span");
      span.style.color=ink(i);
      span.textContent="AB"[i]+" · Rphot "+fmt(m.markers.photosphere ? m.markers.photosphere/m.unit : null)+" · Sonic "+fmt(m.markers.sonic ? m.markers.sonic/m.unit : null);
      return span;
    });
    $("radii").replaceChildren(...radialNotes);
    $("domain").textContent=geo.label+" · solid photosphere · dashed sonic point"+
      (geo.radius!==coord.value?" · profile cursor matched by "+axes[coord.value]:"")+
      (rings?" · blue lower, orange higher in B · grey outside shared coverage":" · shared colour range")+
      (portrait && surfaceTools.physical()?" · Photospheres drawn to scale":"")+
      (!portrait && !valid.length?" · No defined difference for this layer":"");
    backgrounds=(rings?[pair[0]]:pair).map(m=>{
      const base=geo.pos(m.r[0]), extent=geo.pos(m.r.at(-1));
      const surface=m.markers.photosphere?geo.pos(m.markers.photosphere/m.unit):base;
      if(!$("wind").disabled) {
        const rate=knownRates || m.mdot===0?m.mdot:null;
        m.drawWind=window.AtmosphereWind.stream(rate,surface,extent,p=>{
          const r=Math.max(m.r[0],Math.min(m.r.at(-1),geo.at(p)));
          const fraction=k==="ion"?(at(m,r)-low)/(high-low||1):
            temperature(m,r);
          return {
            velocity:value(m.r,m.fields.velocity,r),
            density:m.fields.mass_density?value(m.r,m.fields.mass_density,r,true):null,
            colour:color(clamp(fraction))
          };
        });
      }
      const shellColor=p=>{
        const r=geo.at(p);
        const bounded=Math.max(m.r[0],Math.min(m.r.at(-1),r));
        const heat=temperature(m,bounded);
        if(portrait) {
          const t=at(m,bounded);
          const other=accent?at(m===pair[0]?pair[1]:pair[0],r):null;
          return colours.shell(t,density?density(m,bounded):1-p,opacity?.(m,bounded),
            other==null?0:Math.log(t/other));
        }
        let face;
        if(rings) {
          const d=delta(at(pair[0],r),at(pair[1],r));
          face=d==null?[56,59,68]:divergent(d/(peak||1));
        } else {
          const v=at(m,bounded);
          face=color(clamp((transform(v)-transform(low))/(transform(high)-transform(low)||1)));
        }
        return {face,hot:heat,light:.15+.65*heat};
      };
      return render({factor:1.5,shellColor,cut,portrait,surface,skin:portrait?colours.skin(m):null,base:rings?geo.pos(Math.min(...geo.inner)):base,
                     extent:rings?1:extent});
    });
  }
  function ring(p,stroke,dash=[],width=1) {
    ctx.beginPath(); ctx.arc(cx,cy,p*size,0,2*Math.PI);
    ctx.strokeStyle=stroke; ctx.setLineDash(dash); ctx.lineWidth=width; ctx.stroke();ctx.setLineDash([]);
  }
  function overlay(i,time) {
    const m=pair[i];
    const surface=m.markers.photosphere?geo.pos(m.markers.photosphere/m.unit):geo.pos(m.r[0]);
    const edge=geo.pos(m.r.at(-1));
    if(field.value==="portrait" && cut) surfaceTools.boundaries(ctx,m,r=>geo.pos(r/m.unit));
    if($("wind").checked && !$("wind").disabled) m.drawWind(ctx,time,cut);
    ring(edge,ink(i)+"66");
    if(m.markers.photosphere) ring(surface,ink(i),[],1.6);
    if(m.markers.sonic) ring(geo.pos(m.markers.sonic/m.unit),ink(i),[5,5]);
    if(ticks[i]!=null) ring(geo.pos(ticks[i]),"#ffffffcf",[2,3],1.4);
    if(bounds?.[i]) {
      bounds[i].forEach((v,j)=>ring(geo.pos(m.r[0]*v),"#ffda79",j===1?[]:[2,5],j===1?2:1));
    }
  }
  function paint(time=performance.now()) {
    if(!backgrounds) return;
    cancelAnimationFrame(animation);
    const wide=display.value==="pair", split=display.value==="split";
    const scale=wide?canvas.width/1400:canvas.width/700;
    const divider=7*Number($("divider").value);
    ctx.setTransform(scale,0,0,scale,0,0);
    ctx.clearRect(0,0,wide?1400:700,600);
    pair.forEach((m,i)=>{
      ctx.save();
      if(wide) ctx.translate(700*i,0);
      if(split) {
        ctx.beginPath();ctx.rect(i?divider:0,0,i?700-divider:divider,600);ctx.clip();
        if(!i) {ctx.translate(700,0);ctx.scale(-1,1);}
      }
      if(m.zoom!==1) {
        ctx.translate(cx,cy);ctx.scale(m.zoom,m.zoom);ctx.translate(-cx,-cy);
      }
      if(!isDelta() || !i) ctx.drawImage(backgrounds[i],0,0,700,600);
      if(!showingDisk()) overlay(i,time);
      ctx.restore();
      ctx.fillStyle=ink(i);ctx.font="600 23px system-ui";ctx.textAlign=wide || !i?"left":"right";
      ctx.fillText("AB"[i],wide?700*i+24:i?676:24,42);
    });
    if(split) {
      ctx.fillStyle="#fffc";ctx.fillRect(divider-1,0,2,600);
      ctx.fillRect(divider-5,cy-16,10,32);
    }
    // Keep the formation rings visible while the main portraits are off screen.
    if(bounds) {
      const preview=$("formation-stars");
      const pen=preview.getContext("2d");
      pen.clearRect(0,0,preview.width,preview.height);
      const width=wide?preview.width:preview.width/2;
      pen.drawImage(canvas,(preview.width-width)/2,0,width,preview.height);
    }
    if($("wind").checked && !$("wind").disabled) animation=requestAnimationFrame(paint);
  }
  let dragging=false;
  canvas.onpointerdown=e=>{
    if(display.value==="split") {
      dragging=true;canvas.setPointerCapture(e.pointerId);
    }
    canvas.onpointermove(e);
  };
  canvas.onpointerup=canvas.onpointercancel=()=>{dragging=false;};
  canvas.onpointermove=e=>{
    const rect=canvas.getBoundingClientRect(), fraction=(e.clientX-rect.left)/rect.width;
    if(dragging) {
      $("divider").value=100*fraction;paint();return;
    }
    const wide=display.value==="pair";
    const index=wide?Number(fraction>=.5):isDelta()?0:Number(fraction>Number($("divider").value)/100);
    const x=(wide?fraction*2-index:fraction)*700,y=(e.clientY-rect.top)*600/rect.height;
    if(showingDisk()) return;
    const p=Math.hypot(x-cx,y-cy)/(size*pair[index].zoom);
    const r=geo.at(p);
    if(p<=1 && r>=pair[index].r[0]) select(value(pair[index].r,pair[index].x,r,coord.value==="tau"));
  };
  slider.oninput=()=>select(geo.profiles.at(slider.value/1000));
  $("divider").oninput=()=>paint();
  $("wind").onchange=()=>paint();
  let updateSpectrum=()=>{};
  function refresh(reset=false) {
    geo=geometry();
    $("species-label").hidden=$("stage-label").hidden=field.value!=="ion";
    $("divider-label").hidden=display.value!=="split";
    canvas.classList.toggle("single",display.value!=="pair");
    canvas.width=display.value==="pair"?2100:1050;canvas.height=900;
    prepareStars();
    buildProfiles();
    const ref=pair[0], start=ref.markers.photosphere || ref.fields.radius[0];
    select(reset?value(ref.fields.radius,ref.x,start,coord.value==="tau"):selected);
    updateSpectrum();
  }
  let restorePortrait=false;
  $("structure-tools").onchange=e=>{
    if(e.target===display) {
      portraitOption.disabled=isDelta();
      if(isDelta() && field.value==="portrait") {
        restorePortrait=true;
        field.value="temperature";
      } else if(!isDelta() && restorePortrait) {
        field.value="portrait";
        restorePortrait=false;
      }
    }
    if(e.target===field) restorePortrait=false;
    if(e.target===element) resetStages();
    if(e.target===$("wind")) return;
    if(e.target===$("shade") || e.target===$("residual")) select(selected);
    else refresh(e.target===coord);
  };
  surfaceTools.bind(pair,()=>refresh());
  refresh(true);
  new ResizeObserver(()=>select(selected)).observe($("pair-plots"));
  updateSpectrum=spectra(pair,()=>geo,(regions,wave)=>{
    bounds=regions;
    if(showingDisk() && wave!==selectedWave) showDisks(wave);
    else paint();
    selectedWave=wave;
  });
})();
