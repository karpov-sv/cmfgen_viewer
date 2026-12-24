// A steady stream in display coordinates. The same scales apply to every star.
window.AtmosphereWind=(()=>{
  "use strict";
  const clamp=x=>Math.max(0,Math.min(1,x));
  // Display radii per second at 1000 km/s. Scale launches with motion
  // so changing playback speed leaves the steady tracer density intact.
  const displaySpeed=.10;
  const rate=mdot=>(displaySpeed/.26)*(mdot==null?75:80*Math.log1p(mdot/1e-9)/Math.LN10);
  const speed=v=>displaySpeed*Math.pow(Math.max(0,v)/1000,.28);
  const visibility=rho=>rho==null?1:.25+.75*clamp((Math.log10(rho)+19)/8);

  // Integrate travel time once per layer/scale change. Sampling at equal
  // launch intervals gives slower layers more tracers without frame drift.
  function stream(mdot,base,edge,sample) {
    const launchesPerSecond=rate(mdot), cells=[], step=(edge-base)/512;
    if(!launchesPerSecond || step<=0) return ()=>{};
    let duration=0;
    for(let i=0;i<512;i++) {
      const start=base+i*step;
      const {velocity,density,colour}=sample(start+step/2);
      if(!(velocity>0)) continue;
      const motion=speed(velocity);
      const dt=step/motion;
      const tint=colour.map(v=>Math.round(95+.62*v));
      cells.push({start,time:duration,dt,motion,visible:visibility(density),
                  ink:"rgb("+tint.join(",")+")"});
      duration+=dt;
    }
    if(!cells.length) return ()=>{};
    // Saturate smoothly rather than halving the population at a stride boundary.
    const population=Math.min(2400,duration*launchesPerSecond);
    const injection=population/duration;
    return (ctx,time,cut)=>{
      const {size,cx,cy}=window.AtmosphereRender;
      const launches=time*.001*injection;
      ctx.save();
      ctx.lineWidth=1.6;
      ctx.lineCap="round";
      let i=0;
      for(let id=Math.floor(launches);id>launches-population;id--) {
        const age=(launches-id)/injection;
        while(i+1<cells.length && cells[i+1].time<=age) i++;
        const cell=cells[i];
        const angle=(id*.61803398875-Math.floor(id*.61803398875))*2*Math.PI;
        if(cut && (angle<.65 || angle>2*Math.PI-.92)) continue;
        // A fixed rank per tracer fades the visible fraction with local density.
        const rank=id*.41421356237-Math.floor(id*.41421356237);
        const weight=clamp((cell.visible-rank)*10);
        if(!weight) continue;
        const radius=cell.start+step*(age-cell.time)/cell.dt;
        const phase=(radius-base)/(edge-base);
        const x=Math.cos(angle), y=Math.sin(angle);
        const tail=Math.max(size*base,size*radius-1.6-28*cell.motion);
        ctx.strokeStyle=cell.ink;
        ctx.globalAlpha=.88*weight*clamp(phase*20)*clamp((1-phase)*10);
        ctx.beginPath();
        ctx.moveTo(cx+size*radius*x,cy+size*radius*y);
        ctx.lineTo(cx+tail*x,cy+tail*y);
        ctx.stroke();
      }
      ctx.restore();
    };
  }
  function initialize(control,models) {
    control.disabled=!models.every(m=>m.fields.velocity) ||
      !models.some(m=>m.mdot!==0 && m.fields.velocity.some(v=>v>0));
    control.checked=!control.disabled && !matchMedia("(prefers-reduced-motion: reduce)").matches;
  }
  return {stream,rate,speed,visibility,initialize};
})();
