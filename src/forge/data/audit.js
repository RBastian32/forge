() => {
  const shown = el => el.getClientRects().length && el.checkVisibility({opacityProperty:true,visibilityProperty:true});
  const controls = [...document.querySelectorAll("input,select,textarea,button,a[href],[role=button]")].filter(shown);
  const named = el => [el.innerText,el.title,el.getAttribute("aria-label"),el.querySelector("img")?.alt,
    el.matches('input[type=submit],input[type=button]') ? el.value : "",
    ...Array.from(el.labels||[],l=>l.innerText),
    ...(el.getAttribute("aria-labelledby")||"").split(/\s+/).map(id=>document.getElementById(id)?.innerText)]
    .some(s=>s?.trim());
  const rgb = color => color.startsWith("rgb(") ? color.match(/\d+/g).map(Number) : null;
  const light = color => color.reduce((sum,v,i)=>{
    v/=255;
    return sum+[.2126,.7152,.0722][i]*(v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
  },0);
  const lowContrast = el => {
    const style=getComputedStyle(el), fg=rgb(style.color);
    if(!fg) return false;
    for(let n=el;n;n=n.parentElement){
      const s=getComputedStyle(n);
      if(s.backgroundImage!=="none") return false;
      const bg=rgb(s.backgroundColor);
      if(!bg) continue;
      const a=light(fg), b=light(bg), size=parseFloat(style.fontSize);
      const big=size>=24 || size>=18.67 && Number(style.fontWeight)>=700;
      return (Math.max(a,b)+.05)/(Math.min(a,b)+.05)<(big?3:4.5);
    }
    const size=parseFloat(style.fontSize);
    const big=size>=24 || size>=18.67 && Number(style.fontWeight)>=700;
    return 1.05/(light(fg)+.05)<(big?3:4.5);
  };
  const text=[...document.body.querySelectorAll("*")].slice(0,2500)
    .filter(el=>[...el.childNodes].some(n=>n.nodeType===3 && n.textContent.trim()) && shown(el));
  return {
    contrast:text.filter(lowContrast).length,
    tinyLabels:text.filter(el=>{
      if(!el.matches("svg text,svg tspan")) return false;
      const matrix=el.getScreenCTM();
      return matrix && parseFloat(getComputedStyle(el).fontSize)*Math.hypot(matrix.c,matrix.d)<11;
    }).length,
    smallTargets:controls.filter(el=>Math.min(el.offsetWidth,el.offsetHeight)<24).length,
    unlabelled:controls.filter(el=>!named(el)).length+[...document.querySelectorAll("img:not([alt])")].filter(shown).length,
    heading:[...document.querySelectorAll("h1")].filter(shown).length!==1,
    overflow:document.documentElement.scrollWidth>innerWidth+1,
    controls:controls.length
  };
}
