const assert = require("node:assert/strict");
global.window = {};
const controls = {bands:{value:"He"}, "bands-label":{}, contrast:{value:"1"}, "surface-mode":{value:"enhanced"}};
global.document = {getElementById:id=>controls[id]};
require("../cmfgen_viewer/static/atmosphere_render.js");
require("../cmfgen_viewer/static/portrait.js");
const {natural,scales} = window.StellarPortrait;
assert.deepEqual(natural(6500),[255,255,255]);
assert.ok(natural(30000)[2]>natural(30000)[0]);
const a = {fields:{radius:[1,3],temperature:[30000,10000]},teff:20000,
           ions:{He:{labels:["He I","He II"],fractions:[[.2,.6],[.8,.4]]}}};
const b = {...a,teff:35000};
const pair = scales([a,b]);
assert.equal(a.transitions[0].label,"He II → He I");
assert.equal(a.transitions[0].radius,2.5);
assert.ok(pair.skin(a)[0]>pair.skin(a)[2]);
assert.ok(pair.skin(b)[2]>pair.skin(b)[0]);
assert.deepEqual(pair.skin(a),scales([b,a]).skin(a));
assert.ok(pair.shell(20000,1,1).light>pair.shell(20000,0,0).light);
assert.ok(pair.shell(20000,1,1,.5).face[0]>pair.shell(20000,1,1,-.5).face[0]);
assert.ok(scales([{...a,teff:null}]).skin({teff:null}).every(Number.isFinite));

// Unequal impact and radius grids still share one linear field of view.
controls["physical-size"]={checked:true};
controls["disk-lock"]={checked:true};
document.createElement=()=>{
  const stops=[];
  const ctx={
    scale(){},fillRect(){},beginPath(){},arc(){},fill(){},
    createRadialGradient(){return {addColorStop:(r,colour)=>stops.push(colour)};}
  };
  return {getContext:()=>ctx,stops};
};
const models=[1,2].map(r=>({fields:{radius:[r*6.957]}}));
const sample={impact:[0,1,2],intensity:[1,.8,0],wavelength:6564};
const extended={impact:[0,1,2,3],intensity:[10,8,2,0],wavelength:6564.02};
const {disks}=window.StellarPortrait;
const image=disks(models,[sample,extended],1);
assert.ok(image.label.includes("6.480 R☉"));
assert.equal(image.canvases[0].stops[0],image.canvases[1].stops[0]);
assert.notEqual(image.canvases[0].stops[400],image.canvases[1].stops[400]);
assert.ok(disks(models,[sample,sample],1).label.includes("6.480 R☉"));
assert.equal(disks(models,[sample,{...sample,intensity:[0,0,0]}],1),null);
