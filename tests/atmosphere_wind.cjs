const assert = require("node:assert/strict");
global.window = {AtmosphereRender:{size:254,cx:0,cy:0}};
require("../cmfgen_viewer/static/atmosphere_wind.js");
const {rate,stream} = window.AtmosphereWind;
assert.equal(rate(0),0);
assert.ok(rate(null)>0);
assert.ok(rate(1e-6)>rate(1e-8) && rate(1e-6)<100*rate(1e-8));

function frame({mdot=1e-7, velocity=1000, density=null, time=0, colour=[0,0,255]}={}) {
  const traces=[];
  const ctx={
    save(){}, restore(){}, beginPath(){}, lineTo(){}, stroke(){},
    moveTo(x,y){traces.push([Math.hypot(x,y),this.strokeStyle]);}
  };
  stream(mdot,.25,1,()=>({velocity,density,colour}))(ctx,time,false);
  return traces;
}
const baseline=frame();
// Crossing .75 display radii should retain the original population even
// when playback slows. At the cap a stronger wind must never turn sparser.
assert.equal(baseline.length,Math.ceil(.75/.26*80*Math.log10(101)));
const counts=[1e-7,1e-6,1e-5,1e-4].map(mdot=>frame({mdot,velocity:10}).length);
assert.ok(counts.every((n,i)=>n<=2400 && (!i || n>=counts[i-1])));
assert.equal(counts.at(-1),2400);
assert.deepEqual(frame(),baseline);
assert.equal(frame({mdot:0}).length,0);
assert.equal(frame({velocity:0}).length,0);
assert.equal(frame({velocity:-10}).length,0);
assert.ok(frame({mdot:1e-6}).length>baseline.length);
assert.ok(frame({density:1e-18}).length<frame({density:1e-12}).length);
assert.ok(frame({velocity:100}).length>baseline.length);
assert.ok(frame({velocity:1e-9}).length<=2400);
assert.notEqual(frame({colour:[255,0,0]})[0][1],baseline[0][1]);
// No new launch in the first millisecond. Compare the same tracer's motion.
assert.ok(frame({time:1})[0][0]>frame({velocity:100,time:1})[0][0]);
assert.ok(frame({velocity:100,time:1})[0][0]>baseline[0][0]);

// Both pages honour the same motion preference and available velocity profiles.
const outflow={mdot:1e-7,fields:{velocity:[0,100]}};
const still={...outflow,mdot:0};
function defaults(models,reduced=false) {
  global.matchMedia=query=>{
    assert.equal(query,"(prefers-reduced-motion: reduce)");
    return {matches:reduced};
  };
  const control={};
  window.AtmosphereWind.initialize(control,models);
  return [control.checked,control.disabled];
}
for(const models of [[outflow],[outflow,still]]) {
  assert.deepEqual(defaults(models),[true,false]);
  assert.deepEqual(defaults(models,true),[false,false]);
}
assert.deepEqual(defaults([still]),[false,true]);
assert.deepEqual(defaults([outflow,{fields:{}}]),[false,true]);
