"""Optional correction history is lazy, reversible and safe across async toggles."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which('node') is None, reason='Node.js is required')
def test_optional_history_toggle_and_fetch_races():
    script=Path(__file__).resolve().parents[1]/'cmfgen_viewer/static/model_convergence.js'
    result=subprocess.run([shutil.which('node'),'-e',r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const code=fs.readFileSync(process.argv[1],'utf8');
const current={name:'Current',legendgroup:'Current',x:[10],y:[1]},earlier={name:'Earlier',legendgroup:'Current',showlegend:false,x:[1,2],y:[4,3]};
const luminosity={name:'Luminosity',legendgroup:'Luminosity',x:[10],y:[0.1]},oldLuminosity={name:'Earlier luminosity',legendgroup:'Luminosity',showlegend:false,x:[1,2],y:[-2,0]};
function setup(fetcher,stored=false,empty=false,structural=false,noLuminosity=false) {
 const renders=[],layouts=[],status={textContent:''},toggle={checked:false,dataset:{historyUrl:'/history',historyPreference:'model'},
  addEventListener(name,callback){this[name]=callback;}};
 const makePanel=(group='iterations')=>({hidden:false,dataset:{convergenceGroup:group},classList:{values:new Set(['col-xl-6']),
  toggle(name,on){if(on)this.values.add(name);else this.values.delete(name);},contains(name){return this.values.has(name);}}});
 const panels=[makePanel(),makePanel()];
 const target={dataset:{modelConvergencePlot:'0'},closest(selector){return selector==='[data-convergence-panel]'?panels[0]:null;}};
 const second={dataset:{modelConvergencePlot:'1'},closest(selector){return selector==='[data-convergence-panel]'?panels[1]:null;}};
 const targets=[target,second];
 if(structural){panels.push(makePanel());targets.push({dataset:{modelConvergencePlot:'2'},
  closest(selector){return selector==='[data-convergence-panel]'?panels[2]:null;}});
  for(const group of ['grey','checkpoints','checkpoints']){
   const index=panels.length;panels.push(makePanel(group));
   targets.push({dataset:{modelConvergencePlot:String(index)},
    closest(selector){return selector==='[data-convergence-panel]'?panels[index]:null;}});
  }
 }
 let calls=0;const storage=new Map(stored?[['cmfgen:correction-history:model','1']]:[]);
 vm.runInNewContext(code,{document:{getElementById(){return {textContent:JSON.stringify([
  {history_key:'data',data:empty?[]:[current],layout:{},config:{}},
  {history_key:'luminosity_data',data:empty||noLuminosity?[]:[luminosity],layout:{},config:{}},
  ...(structural?['Structure','Grey','Temperature','Temperature change'].map(name=>({data:[{name,x:[10],y:[0.5]}],
   ...(name==='Structure'?{history_key:'structural_data'}:{}),layout:{},config:{}})):[])])};},
  querySelector(selector){return selector==='[data-correction-history-toggle]'?toggle:status;},
  querySelectorAll(){return targets;}},
  fetch(...args){calls++;return fetcher(...args);},window:{
   CmfgenPlotTheme:{layout: value=>value},
   Plotly:{newPlot(){return Promise.resolve();},react(target,data,layout){layouts.push(layout);renders.push(JSON.parse(JSON.stringify(data)));}},
   localStorage:{getItem(key){return storage.get(key);},setItem(key,value){storage.set(key,value);}}}});
 return {toggle,status,renders,layouts,panels,get calls(){return calls;}};
}
const response={ok:true,json(){return Promise.resolve({data:[earlier],luminosity_data:[oldLuminosity],run_count:1,record_count:2,note:'Separate runs',limited:false});}};
const oldStructure={name:'Earlier structure',legendgroup:'Structure',showlegend:false,x:[1],y:[2]};
const structuralResponse={ok:true,json(){return response.json().then(value=>({...value,structural_data:[oldStructure]}));}};
(async()=>{
 const withStructure=setup(()=>Promise.resolve(structuralResponse),false,false,true);
 withStructure.toggle.checked=true;await withStructure.toggle.change();
 assert(withStructure.renders.some(data=>JSON.stringify(data)===JSON.stringify([oldStructure,{name:'Structure',x:[10],y:[0.5],legendgroup:'Structure'}])),
  'earlier structural corrections precede the current ones and share its legend entry');
 const mixed=setup(()=>Promise.resolve(response),false,false,true,true);
 assert(mixed.panels[1].hidden,'missing luminosity starts hidden');
 assert(mixed.panels[2].classList.contains('col-xl-6'),'two visible plots share a row');
 mixed.toggle.checked=true;await mixed.toggle.change();
 assert(!mixed.panels[1].hidden,'history reveals luminosity');
 assert(mixed.renders.some(data=>JSON.stringify(data)===JSON.stringify([{name:'Structure',x:[10],y:[0.5],legendgroup:'Structure'}])),
  'a history without structural records leaves the current structure plot alone');
 assert(mixed.panels[2].classList.contains('col-xl-4'),'three iteration plots share a row');
 assert(!mixed.panels[2].classList.contains('col-xl-6'));
 assert(mixed.panels[3].classList.contains('col-xl-12'),'grey plot has its own full row');
 assert(mixed.panels[4].classList.contains('col-xl-6')&&mixed.panels[5].classList.contains('col-xl-6'),
  'checkpoint plots share another row');
 mixed.toggle.checked=false;await mixed.toggle.change();
 assert(mixed.panels[1].hidden);
 assert(mixed.panels[2].classList.contains('col-xl-6'),'turning history off restores paired widths');
 assert(!mixed.panels[2].classList.contains('col-xl-12'));
 assert(!mixed.panels[2].classList.contains('col-xl-4'));
 assert(mixed.panels[3].classList.contains('col-xl-12'),'history changes leave the grey row unchanged');
 assert(mixed.panels[4].classList.contains('col-xl-6')&&mixed.panels[5].classList.contains('col-xl-6'));
 const empty=setup(()=>Promise.resolve(response),false,true);
 assert(empty.panels.every(panel=>panel.hidden),'empty current panels start hidden');
 empty.toggle.checked=true;await empty.toggle.change();
 assert(empty.panels.every(panel=>!panel.hidden),'history reveals both panels');
 assert.equal(empty.renders.at(-2)[0].showlegend,true,'without a current trace, the earlier run keeps the legend entry');
 assert.equal(empty.layouts.at(-1).legend.tracegroupgap,0,'grouped legend keeps the ungrouped item spacing');
 empty.toggle.checked=false;await empty.toggle.change();
 assert(empty.panels.every(panel=>panel.hidden),'turning history off hides empty panels again');
 const state=setup(()=>Promise.resolve(response));
 assert.equal(state.calls,0,'history must not load by default');
 assert(state.panels.every(panel=>!panel.hidden),'current points remain visible without history');
 state.toggle.checked=true;await state.toggle.change();
 assert.deepEqual(state.renders.at(-1),[oldLuminosity,luminosity]);
 assert.equal(state.calls,1);assert.deepEqual(state.renders.at(-2),[earlier,current]);
 state.toggle.checked=false;await state.toggle.change();assert.deepEqual(state.renders.at(-2),[current]);
 assert.deepEqual(state.renders.at(-1),[luminosity]);
 state.toggle.checked=true;await state.toggle.change();assert.equal(state.calls,1,'reuse loaded data');
 assert.deepEqual(state.renders.at(-2),[earlier,current]);
 let finish;const raced=setup(()=>new Promise(resolve=>finish=resolve));
 raced.toggle.checked=true;const loading=raced.toggle.change();
 raced.toggle.checked=false;await raced.toggle.change();finish(response);await loading;
 assert.equal(raced.toggle.checked,false);assert.deepEqual(raced.renders.at(-2),[current]);
 const failed=setup(()=>Promise.reject(new Error('unavailable')));
 failed.toggle.checked=true;await failed.toggle.change();assert.equal(failed.toggle.checked,false);
 assert(failed.status.textContent.includes('retry'));
 failed.toggle.checked=true;await failed.toggle.change();assert.equal(failed.calls,2);
 const remembered=setup(()=>Promise.resolve(response),true);
 await new Promise(setImmediate);assert.equal(remembered.calls,1);assert.equal(remembered.toggle.checked,true);
 assert.deepEqual(remembered.renders.at(-2),[earlier,current]);
})().catch(error=>{console.error(error);process.exitCode=1;});
''',str(script)],capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr
