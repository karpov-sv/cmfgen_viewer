// Shared scales and labels for single and paired portraits.
window.StellarPortrait=(()=>{
  "use strict";
  const $=id=>document.getElementById(id);
  const clamp=x=>Math.max(0,Math.min(1,x));
  const mix=(a,b,t)=>a.map((v,i)=>v+(b[i]-v)*clamp(t));
  const mode=()=>$("surface-mode").value;
  const gain=()=>Number($("contrast").value);
  const physical=()=>!!$("physical-size")?.checked;
  const disk=()=>mode()==="disk";
  let lockedExtent;
  function bind(models,refresh) {
    const bands=$("bands");
    for(const name of Object.keys(models[0].ions).sort()) {
      if(models.every(m=>m.ions[name])) bands.add(new Option(name,name));
    }
    const size=$("physical-size");
    if(size) size.disabled=models.some(m=>!m.rphot || !m.markers.photosphere);
    let timer;
    $("portrait-tools").onchange=event=>{
      if(event.target===size || !$("disk-lock").checked) lockedExtent=null;
      clearTimeout(timer);
      refresh();
    };
    $("contrast").oninput=()=>{
      $("gain").textContent=gain()+"×";
      clearTimeout(timer);
      timer=setTimeout(refresh,100);
    };
  }
  function controls(active,cut) {
    $("portrait-tools").hidden=!active;
    $("bands-label").hidden=disk() || !cut || $("bands").length===1;
    $("contrast-label").hidden=disk();
    $("lock-label").hidden=!disk();
    if($("accent-label")) $("accent-label").hidden=disk() || !cut;
  }
  // Three samples of Planck radiance, white-balanced at 6500 K. This is
  // an approximate colour cue, not synthetic photometry.
  function natural(t) {
    const rgb=[610,550,460].map(nm=>Math.expm1(1.43878e7/(nm*6500))/Math.expm1(1.43878e7/(nm*t)));
    const max=Math.max(...rgb);
    return rgb.map(v=>255*Math.pow(v/max,1/2.2));
  }
  function scales(models) {
    const bands=$("bands").value && !$("bands-label").hidden;
    for(const m of models) m.transitions=bands?transitions(m):[];
    const temps=models.flatMap(m=>m.fields.temperature);
    const low=Math.min(...temps),high=Math.max(...temps);
    const effective=models.map(m=>m.teff).filter(t=>t>0);
    const pivot=effective.length===2?Math.sqrt(effective[0]*effective[1]):25000;
    const maximum=effective.length===2?Math.max(...effective):Math.max(35000,...effective);
    const contrast=gain();
    const enhanced=mode()==="enhanced";
    return {
      skin(m) {
        if(!m.teff) return [176,202,234];
        const offset=Math.tanh(contrast*6*Math.log(m.teff/pivot));
        const rgb=enhanced?mix([217,218,224],offset<0?[255,150,78]:[84,180,255],Math.abs(offset)):natural(m.teff);
        // Compress the T_eff^4 flux range so a cooler companion stays visible.
        const brightness=.44+.56*Math.pow((m.teff/maximum)**4,.22);
        return rgb.map(v=>v*brightness);
      },
      shell(t,density,opacity,delta=0) {
        const f=high===low ? .5:Math.log(t/low)/Math.log(high/low);
        const hot=clamp(.5+(f-.5)*contrast);
        const rgb=window.AtmosphereRender.color(hot);
        const light=.36+.39*density+.33*(opacity??density);
        const face=mix(rgb,delta<0?[32,142,255]:[255,92,42],Math.abs(delta)*contrast*2);
        return {face:face.map(v=>v*light),light,hot};
      },
      legend() {
        return (enhanced?"Surface orange → blue · neutral at "+Math.round(pivot)+" K":"Approximate blackbody colour")+
          " · Shells blue → red · "+Math.round(low)+"–"+Math.round(high)+" K"+
          (effective.length<models.length?" · Grey-blue surface where Tₑff is missing":"")+
          (bands?" · "+models.map((m,i)=>(models.length>1?"AB"[i]+" ":"")+
            (m.transitions.map(t=>t.label).join(", ") || "no dominant ion change")).join(" · "):"");
      }
    };
  }

  // Mark the interpolated crossover of the two dominant ion fractions.
  function transitions(model) {
    const ion=model.ions[$("bands").value];
    if(!ion) return [];
    const result=[];
    const dominant=i=>ion.fractions.reduce((best,row,j)=>row[i]>ion.fractions[best][i]?j:best,0);
    const r=model.fields.radius;
    let prev=dominant(0);
    for(let i=1;i<r.length;i++) {
      const next=dominant(i);
      if(next===prev) continue;
      const diff=j=>ion.fractions[prev][j]-ion.fractions[next][j];
      const f=diff(i-1)/(diff(i-1)-diff(i));
      result.push({radius:r[i-1]+f*(r[i]-r[i-1]),label:ion.labels[prev]+" → "+ion.labels[next],
                   ink:["#ffde81","#70fff1","#ff98ee","#abff84"][next%4]});
      prev=next;
    }
    return result;
  }
  function boundaries(ctx,model,position) {
    if(!model.transitions.length) return;
    const {size,cx,cy}=window.AtmosphereRender;
    ctx.save();
    for(const {radius,ink} of model.transitions) {
      ctx.beginPath();ctx.arc(cx,cy,position(radius)*size,-.92,.65);
      ctx.strokeStyle="#091322";ctx.lineWidth=4;ctx.stroke();
      ctx.strokeStyle=ink;ctx.lineWidth=2;ctx.stroke();
    }
    ctx.restore();
  }

  // IP_DATA uses impact parameters in units of each star's inner radius.
  // Never apply the cutaway's expanded coordinate to a projected disk.
  function disks(models,samples,factor) {
    const {size,cx,cy}=window.AtmosphereRender;
    const units=models.map(m=>physical()?m.fields.radius[0]/6.957:1);
    const peaks=samples.map(s=>Math.max(0,...s.intensity));
    if(peaks.some(p=>!p)) return null;
    const autoExtent=Math.max(...samples.map((s,i)=>{
      const last=s.intensity.findLastIndex(v=>v>peaks[i]*.001);
      return units[i]*Math.max(1,s.impact[Math.min(last+1,s.impact.length-1)]);
    }))*1.08;
    if($("disk-lock").checked && !lockedExtent) lockedExtent=autoExtent;
    const extent=lockedExtent || autoExtent;
    const canvases=samples.map((s,i)=>{
      const canvas=document.createElement("canvas");
      canvas.width=700*factor;canvas.height=600*factor;
      const c=canvas.getContext("2d");
      c.scale(factor,factor);
      c.fillStyle="#060b17";c.fillRect(0,0,700,600);
      const gradient=c.createRadialGradient(cx,cy,0,cx,cy,size);
      let j=1;
      for(let n=0;n<=1024;n++) {
        const r=n/1024*extent/units[i];
        while(j<s.impact.length-1 && s.impact[j]<r) j++;
        const f=clamp((r-s.impact[j-1])/(s.impact[j]-s.impact[j-1]));
        const v=r>s.impact.at(-1)?0:s.intensity[j-1]*(1-f)+s.intensity[j]*f;
        const light=Math.sqrt(clamp(v/peaks[i]));
        gradient.addColorStop(n/1024,"rgb("+(6+226*light)+","+(11+233*light)+","+(23+232*light)+")");
      }
      c.fillStyle=gradient;c.beginPath();c.arc(cx,cy,size,0,2*Math.PI);c.fill();
      return canvas;
    });
    const label=samples.map((s,i)=>(samples.length>1?"AB"[i]+" ":"")+s.wavelength.toFixed(3)+" Å").join(" · ")+
      " · Linear radius to "+extent.toPrecision(4)+(physical()?" R☉":" Rᵢₙ")+" · √(I / own peak)"+
      (extent<autoExtent/1.08?" · Emission beyond locked scale":"");
    return {canvases,label};
  }
  return {bind,controls,scales,boundaries,disks,disk,physical,natural};
})();
