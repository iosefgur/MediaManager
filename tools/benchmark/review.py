"""Build a local page for judging faces, scenes and captions. Uses no network; stays in the private folder."""
import json
import pathlib

PRIVATE = pathlib.Path(r"D:\MediaManagerData\private")
PAGE = """<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Photo AI review</title>
<style>
body{font:16px/1.5 system-ui;margin:0 auto;max-width:1100px;padding:16px;background:#fff;color:#1c1c1c}
#tally{position:sticky;top:0;background:#fff;border-bottom:1px solid #bbb;padding:8px 0;z-index:1}
article{display:flex;flex-wrap:wrap;gap:20px;padding:24px 0;border-bottom:1px solid #ddd}
svg{flex:1 1 420px;max-width:560px;max-height:560px}.info{flex:1 1 340px}
label{display:block;padding:8px;border:1px solid #ccc;border-radius:6px;margin:8px 0;cursor:pointer}
label:has(:checked){border-color:#0a58ca;background:#eef4ff}small{color:#555}
</style><h1>Photo AI review</h1>
<p>Pick the best caption for each photo. This page and your photos stay on this PC.<br>
Face boxes: <b style="color:#0a7a2f">solid green = larger model</b>, <b style="color:#c22">dashed red = smaller model</b>.</p>
<div id="tally" role="status"></div><main></main>
<script id="data" type="application/json">__DATA__</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent),NS='http://www.w3.org/2000/svg',votes={};
const el=(t,text,p)=>{const e=document.createElement(t);if(text)e.textContent=text;p&&p.append(e);return e};
const svg=(t,a,p)=>{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);p&&p.append(e);return e};
const names=Object.keys(D.captions),options=[...names,'None is acceptable'];
function tally(){const c=options.map(n=>n+': '+Object.values(votes).filter(v=>v===n).length);
 document.getElementById('tally').textContent='Reviewed '+Object.keys(votes).length+' of '+D.photos.length+(Object.keys(votes).length<D.photos.length?'. Model names appear when you finish.':' | '+c.join(' | '))}
for(const p of D.photos){
 const a=el('article','',document.querySelector('main'));
 const s=svg('svg',{viewBox:`0 0 ${p.width} ${p.height}`,role:'img','aria-label':'Photo '+p.id},a);
 svg('image',{href:'previews/'+p.id+'.webp',width:p.width,height:p.height},s);
 for(const [m,color,dash] of [['buffalo_l','#0a7a2f',''],['buffalo_s','#c22','12 8']])
  for(const b of p.faces[m])svg('rect',{x:b[0],y:b[1],width:b[2]-b[0],height:b[3]-b[1],fill:'none',stroke:color,'stroke-width':5,'stroke-dasharray':dash},s);
 const i=el('div','',a);i.className='info';
 el('b','Scene guesses: ',i);el('span',p.scenes.join(', '),i);
 options.forEach((n,k)=>{const l=el('label','',i),r=el('input','',l);r.type='radio';r.name=p.id;
  r.onchange=()=>{votes[p.id]=n;tally()};
  const c=D.captions[n]?.[p.id];
  // Model names are hidden until the end so they do not influence the choice.
  el('span',' '+(k<names.length?(c?c.caption:'(no caption)'):n),l);
  if(c&&c.scene){el('br','',l);el('small',c.scene+' — '+[].concat(c.objects||[]).join(', '),l)}});
}
tally();
</script></html>"""

captions = json.loads((PRIVATE / "captions.json").read_text(encoding="utf-8"))
captions = {n: c for n, c in captions.items() if c}
wanted = {photo for c in captions.values() for photo in c}
photos = [d for d in json.loads((PRIVATE / "vision_details.json").read_text(encoding="utf-8")) if d["id"] in wanted]
data = json.dumps({"photos": photos, "captions": captions}, ensure_ascii=False).replace("<", "\\u003c")
(PRIVATE / "review.html").write_text(PAGE.replace("__DATA__", data), encoding="utf-8")
print(f"review page: {len(photos)} photos, {len(captions)} models")
