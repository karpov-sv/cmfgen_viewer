// Coordinates in units of the inner radius. All scales start at zero at Rᵢₙ.
(() => {
  const scale=document.getElementById("scale");
  const axes={
    expanded:{forward:r=>Math.log1p(1000*(r-1)), inverse:x=>1+Math.expm1(x)/1000},
    log:{forward:Math.log, inverse:Math.exp},
    linear:{forward:r=>r-1, inverse:x=>1+x}
  };
  const requested=new URLSearchParams(location.search).get("radius");
  if (Object.hasOwn(axes,requested)) scale.value=requested;
  function update() {
    window.radiusAxis=axes[scale.value];
  }
  scale.addEventListener("change",update);
  update();
})();
