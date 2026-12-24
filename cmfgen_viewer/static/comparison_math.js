// Coordinates may decrease outwards (optical depth). Never extrapolate.
window.ComparisonMath=(()=>{
  function monotonic(x) {
    const sign=Math.sign(x.at(-1)-x[0]);
    return sign!==0 && x.every((v,i)=>Number.isFinite(v) && (!i || sign*(v-x[i-1])>0));
  }
  function bracket(x,v) {
    let i=0, j=x.length-1;
    const sign=x[j]>x[0]?1:-1;
    if (!Number.isFinite(v) || sign*(v-x[0])<0 || sign*(v-x[j])>0) return null;
    while(j-i>1) {
      const m=(i+j)>>1;
      if(sign*(v-x[m])>=0) i=m; else j=m;
    }
    return [i,(v-x[i])/(x[j]-x[i])];
  }
  function value(x,y,v,log=false,logX=false) {
    const b=bracket(x,v);
    if(!b) return null;
    const [i,f]=b, a=y[i], z=y[i+1];
    if(!f) return a;
    if(f===1) return z;
    const t=logX?Math.log(v/x[i])/Math.log(x[i+1]/x[i]):f;
    if(a==null || z==null) return null;
    return log ? Math.exp((1-t)*Math.log(a)+t*Math.log(z)) : (1-t)*a+t*z;
  }
  function difference(a,b,mode) {
    if(a==null || b==null) return null;
    if(mode==="relative") return a===0?null:100*(b-a)/a;
    if(mode==="ratio") return a>0 && b>0 ? Math.log10(b)-Math.log10(a) : null;
    return b-a;
  }
  function extent(series) {
    let low=Infinity, high=-Infinity;
    for(const values of series) for(const v of values) if(Number.isFinite(v)) {
      low=Math.min(low,v); high=Math.max(high,v);
    }
    return [low,high];
  }
  function axis(low,high,forward=v=>v,inverse=v=>v) {
    const a=forward(low), width=forward(high)-a;
    return {pos:v=>(forward(v)-a)/width,
            at:t=>t===0?low:t===1?high:inverse(a+width*t)};
  }
  return {monotonic,bracket,value,difference,extent,axis};
})();
