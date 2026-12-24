// Shared, deterministic surface texture for single and paired cutaways.
window.AtmosphereRender=(()=>{
  "use strict";
  const size=254, cx=350, cy=294;
  const mix=(a,b,t)=>a+(b-a)*t;
  // A fixed noise field keeps surface granulation and coronal streaks stable on export.
  let seed = 937;
  const random = () => (seed = seed*16807 % 2147483647)/2147483647;
  const noise = Float32Array.from({length:65536}, random);
  function texture(x,y) {
    const i = Math.floor(x), j = Math.floor(y);
    const a = i & 255, b = (i+1)&255, c = (j&255)*256, d = ((j+1)&255)*256;
    return mix(mix(noise[a+c],noise[b+c],x-i), mix(noise[a+d],noise[b+d],x-i), y-j);
  }
  const palette = [[30,28,90],[52,94,194],[45,204,217],[255,206,113],[255,104,75]];
  function color(t) {
    const u = t*(palette.length-1), i = Math.min(Math.floor(u),palette.length-2);
    return palette[i].map((v,j) => mix(v,palette[i+1][j],u-i));
  }
  // Rasterize once per geometry/layer change. Only the overlays animate.
  function render({factor, shellColor, cut, portrait, surface, base, extent=1, skin=null}) {
    const canvas = document.createElement("canvas");
    const w = canvas.width = 700*factor, h = canvas.height = 600*factor;
    const pen = canvas.getContext("2d"), image = pen.createImageData(w,h);
    const lut = Array.from({length:4097}, (_,i) => shellColor(i/4096));
    const tint = lut[Math.min(4096,Math.round(surface*4096))].hot;
    const [sr,sg,sb]=skin || [135+106*tint,222,304];
    for (let j=0, p=0; j<h; j++) {
      const y = (j/factor-cy)/size;
      for (let i=0; i<w; i++) {
        const x = (i/factor-cx)/size, d = Math.sqrt(x*x+y*y);
        const angle = Math.atan2(y,x);
        const {face, light} = lut[Math.min(4096,Math.round(d*4096))];
        const wedge = cut ? angle > -.92 && angle < .65 : !portrait;
        const height = Math.abs(d-surface);
        const edge = Math.exp(-height*36);
        const rays = texture(angle*105,d*4)*.5 + texture(angle*440,d*9)*.3 + texture(angle*20,d*2)*.6;
        const haze = Math.exp(-height*5);
        let red, green, blue;
        if (d < base && wedge) {
          const glow = Math.pow(d/base,4);
          red=31+49*glow; green=21+19*glow; blue=47+17*glow;
        } else if (wedge && d <= extent) {
          const shade = portrait ? .98 - .34*Math.exp(-14*Math.min(angle+.92,.65-angle)) : 1;
          const rim=portrait?edge*edge*83:0;
          red=face[0]*shade+rim; green=face[1]*shade+rim; blue=face[2]*shade+rim;
        } else if (d < surface) {
          const z = Math.sqrt(1-(d/surface)**2);
          const u = x/(1+z), v = y/(1+z);
          const granules = texture(280*u,280*v)*.23 + texture(98*u,98*v)*.15 +
            texture(29*u,29*v)*.14 + texture(9*u,9*v)*.12;
          const shine = .19 + granules + .43*z - .12*(x+y) + .21*edge;
          red=sr*shine; green=sg*shine; blue=sb*shine;
        } else {
          const corona = (haze*(.22+light)*rays*rays + edge*.89);
          const halo=skin && d<=extent ? corona : 0;
          if(skin) {
            red=6+halo*sr*.65; green=11+halo*sg*.8; blue=23+halo*sb;
          } else {
            red=6+corona*80; green=11+corona*160; blue=23+corona*269;
          }
        }
        image.data[p++]=red; image.data[p++]=green; image.data[p++]=blue; image.data[p++]=255;
      }
    }
    pen.putImageData(image,0,0);
    pen.scale(factor,factor);
    for (const [x,y,a] of stars) {
      if (Math.hypot(x-cx,y-cy) < size) continue;
      pen.fillStyle = 'rgba(190,221,255,'+a+')';
      pen.beginPath(); pen.arc(x,y,a*1.25,0,Math.PI*2); pen.fill();
    }
    return canvas;
  }
  const stars = Array.from({length:480}, () => [random()*700,random()*600,random()*.7]);
  return {render, color, palette, random, size, cx, cy};
})();
