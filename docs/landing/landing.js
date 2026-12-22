import gsap from 'gsap';
import {ScrollTrigger} from 'gsap/ScrollTrigger';
import {SplitText} from 'gsap/SplitText';
import Lenis from 'lenis';
import {HOP} from './data.js';
gsap.registerPlugin(ScrollTrigger,SplitText);
const calm=matchMedia('(prefers-reduced-motion:reduce)').matches,$=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
const small=()=>innerWidth<761,clamp=gsap.utils.clamp,tall=innerHeight>innerWidth*1.05,R='landing/r/',T=tall?'-m':'';

/* ---------- page basics: logo, the province / carrier control, entrances, copy button ---------- */
const LOGO='<svg viewBox="1 1 14 14" aria-hidden="true"><path fill="currentColor" d="M1 4h4v3h6v3H5v5H1z"/><path fill="var(--logo-hop,#6bce66)" d="M11 1h4v11h-4z"/></svg>';
document.querySelectorAll('[data-brand]').forEach(e=>{e.classList.add('brand');e.innerHTML=LOGO+'Hop'});
function control(root,state,onChange){
  const sel=root.querySelector('select'),btns=[...root.querySelectorAll('[data-isp]')];
  const order=['四川','广东','上海','北京','江苏','浙江','湖北','福建','山东','河南'];
  const ps=[...order,...HOP.provinces.filter(p=>!order.includes(p))];
  sel.innerHTML=ps.map(p=>`<option>${p}</option>`).join('');
  const sync=()=>{sel.value=state.p;btns.forEach((b,k)=>b.setAttribute('aria-pressed',k===state.i));onChange(state)};
  sel.onchange=()=>{state.p=sel.value;state.touched=true;sync()};
  btns.forEach((b,k)=>b.onclick=()=>{state.i=k;state.touched=true;sync()});
  sync();return sync;
}
const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting){e.target.classList.add('in');io.unobserve(e.target)}}),{rootMargin:'0px 0px -8% 0px'});
document.querySelectorAll('.rise').forEach(e=>io.observe(e));
document.querySelectorAll('[data-copy]').forEach(b=>b.onclick=async()=>{
  await navigator.clipboard.writeText(document.querySelector(b.dataset.copy).textContent.trim());
  const t=b.textContent;b.textContent='已复制';setTimeout(()=>b.textContent=t,1600)});

/* ---------- rendered footage: clips that play, and sequences that follow the scroll ---------- */
const picture=u=>{const i=new Image();i.decoding='async';i.src=u;return i};
const clip=n=>{const v=document.createElement('video');Object.assign(v,{src:R+n+T+'.mp4',muted:true,loop:true,playsInline:true,preload:'auto'});v.still=picture(R+n+T+'.webp');return v};
const frameOf=v=>v.readyState>=2?v:v.still;
const wide=i=>i.videoWidth||i.naturalWidth||i.width,high=i=>i.videoHeight||i.naturalHeight||i.height;
const ready=i=>i&&(i instanceof HTMLImageElement?i.complete&&i.naturalWidth:i instanceof HTMLVideoElement?i.readyState>=2:true);
class Seq{
  constructor(name,n){this.n=n;this.url=k=>`${R}${name}${T}/${String(k).padStart(3,'0')}.webp`;this.blob=[];this.bmp=new Map;this.busy=new Set;this.f=0;this.v=0}
  load(){if(this.q)return;const o=[];for(const s of [16,8,4,2,1])for(let k=0;k<this.n;k+=s)if(!o.includes(k))o.push(k);if(!o.includes(this.n-1))o.splice(1,0,this.n-1);this.q=o;for(let i=0;i<6;i++)this.next()}
  next(){const k=this.q.shift();if(k===undefined)return;fetch(this.url(k)).then(r=>r.ok?r.blob():Promise.reject()).then(b=>{this.blob[k]=b;if(k===0)this.want(0)}).catch(()=>{}).finally(()=>this.next())}
  want(i){ /* keep a window of decoded frames around the playhead */
    for(let d=0;d<9;d++)for(const k of d?[i+d,i-d]:[i])if(this.blob[k]&&!this.bmp.has(k)&&!this.busy.has(k)&&this.busy.size<4){this.busy.add(k);createImageBitmap(this.blob[k]).then(b=>{this.bmp.set(k,b)}).finally(()=>this.busy.delete(k))}
    if(this.bmp.size>26)for(const[k,b]of this.bmp)if(Math.abs(k-i)>12){b.close();this.bmp.delete(k)}}
  near(i){if(this.bmp.has(i))return this.bmp.get(i);let best,bd=99;for(const[k,b]of this.bmp){const d=Math.abs(k-i);if(d<bd){bd=d;best=b}}return best}
}
const hero=clip('hero'),line=clip('line'),fly=new Seq('fly',90),end=new Seq('end',54);
/* decoded off the main thread, so the first paint of a full-screen photo does not stall the scroll */
const decoded=u=>{const o={};fetch(u).then(r=>r.blob()).then(createImageBitmap).then(b=>{o.b=b}).catch(()=>{});return o};
const plate=decoded(R+'plate.webp'),city=['shanghai','hongkong','tokyo'].map(n=>decoded(`landing/${n}.webp`)),focus=[[.5,.46],[.5,.56],[.5,.56]];
const LV=61,bar=[];const loadBars=()=>{if(bar.length)return;for(let k=0;k<LV;k++)bar[k]=picture(`${R}bar/${String(k).padStart(3,'0')}.webp`)};
hero.addEventListener('canplay',()=>{fly.load();loadBars()},{once:true});setTimeout(()=>{fly.load();loadBars()},2500);

/* ---------- stage ---------- */
const cv=$('#gl'),g=cv.getContext('2d',{alpha:false});let vw=0,vh=0,dpr=1;
function size(){const w=innerWidth,h=cv.clientHeight;if(w===vw&&h===vh)return;vw=w;vh=h;dpr=Math.min(devicePixelRatio||1,2,2880/w);cv.width=Math.round(w*dpr);cv.height=Math.round(h*dpr)}
size();addEventListener('resize',size);
const mouse={x:0,y:0,tx:0,ty:0};addEventListener('pointermove',e=>{mouse.tx=e.clientX/innerWidth-.5;mouse.ty=e.clientY/innerHeight-.5});
const S={fly:0,ph:0,zoom:1.14,dark:1},lat={g:0},E={p:0};let mode='open';
/* where a point of the footage lands on screen */
const box=(iw,ih,z=1,fx=.5,fy=.5)=>{const s=Math.max(vw/iw,vh/ih)*z,w=iw*s,h=ih*s;return[clamp(vw-w,0,vw/2-w*fx),h<vh?vh-h:clamp(vh-h,0,vh/2-h*fy),w,h]};
const paint=(i,z=1,a=1,fx,fy,oy=0,par=1)=>{if(!ready(i)||a<=0)return;const[x,y,w,h]=box(wide(i),high(i),z*(1+.022*par),fx,fy);g.globalAlpha=a;g.drawImage(i,x-mouse.x*vw*.018*par,y-mouse.y*vh*.018*par+oy,w,h);g.globalAlpha=1};
const grain=(()=>{const c=document.createElement('canvas');c.width=c.height=192;const x=c.getContext('2d'),d=x.createImageData(192,192);for(let i=0;i<d.data.length;i+=4){d.data[i]=d.data[i+1]=d.data[i+2]=Math.random()*255;d.data[i+3]=15}x.putImageData(d,0,0);return c})();
let gp;const noise=()=>{gp=gp||g.createPattern(grain,'repeat');const a=calm?0:Math.random()*192|0,b=calm?0:Math.random()*192|0;g.save();g.setTransform(1,0,0,1,-a,-b);g.globalCompositeOperation='overlay';g.fillStyle=gp;g.fillRect(a,b,cv.width,cv.height);g.restore()};
const play=(v,on)=>{if(calm)return;if(on&&v.paused)v.play().catch(()=>{});else if(!on&&!v.paused)v.pause()};
/* narrower desktop windows: show a little more of the frame so the whole mark fits, and return to full size for the fly-through */
const FIT=.86;const aim=()=>{const v=Math.min(1,vw/vh*.5625),k=1-clamp(0,1,(S.fly-.5)/.25),e=k*k*(3-2*k);if(tall)return[1,.5];const z=v<FIT?1+(v/FIT-1)*e:1,a=.985-Math.max(v,Math.min(FIT,1))/2;return[z,.5+(a-.5)*e]};
const skyEdge=z=>{const top=vh*(1-z*1.022);if(top<=0)return;const q=g.createLinearGradient(0,top-2,0,top+vh*.07);q.addColorStop(0,'#030503');q.addColorStop(1,'rgba(3,5,3,0)');g.fillStyle='#030503';g.fillRect(0,0,vw,top-1);g.fillStyle=q;g.fillRect(0,top-2,vw,vh*.07+2)};
const seq=(s,p,z,fx)=>{const f=clamp(0,s.n-1,p*(s.n-1)),i=Math.floor(f);s.v+=(Math.abs(f-s.f)-s.v)*.12;s.f=f;const r=Math.round(f-i),t=r+(f-i-r)*clamp(0,1,s.v*9-.15);if(t>.98){s.want(i+1);const b=s.bmp.get(i+1);if(b){paint(b,z,1,fx);return true}}s.want(Math.round(f));const a=s.near(i);if(!a)return false;paint(a,z,1,fx);if(t>.02&&s.bmp.has(i)&&s.bmp.has(i+1))paint(s.bmp.get(i+1),z,t,fx);return true};

/* ---------- the machines, one glass gauge each ---------- */
const nodes=HOP.nodes.filter(n=>n.ms['上海']&&n.ms['上海'][0]),N=nodes.length,tags=$('.tags');
const B=nodes.map((n,i)=>{const e=document.createElement('div');e.className='tag';e.innerHTML=`<span>${n.n}</span><b class="num"></b>`;tags.append(e);return{n,e,b:e.lastChild,x:i,vx:0,v:0,vv:0,k:i,ms:0,seen:-1,j:0,vj:0}});
const st={p:'上海',i:0},run={t:0,k:-1};
control($('.ctl'),st,s=>{B.map(b=>(b.ms=b.n.ms[s.p][s.i]||400,b)).slice().sort((a,b)=>a.ms-b.ms).forEach((b,k)=>b.k=k);if(lat.g<.05)B.forEach(b=>b.x=b.k);run.t=0;run.k=-1});
const SPR={w:360,h:1350,top:.0756,foot:.677,body:.445};
function drawBars(dt,oy=0){
  const m=small(),show=m?5:vw<1000?8:N,side=m?20:vw*.026,pitch=(vw-side*2)/show,ground=vh*(m?.86:.875);
  const room=ground-vh*(m?.50:.455),full=SPR.h*(SPR.foot-SPR.top),k=Math.min(pitch*(m?.62:.70)/(SPR.w*SPR.body),room/full),sw=SPR.w*k,sh=SPR.h*k;
  if(!calm&&lat.g>.8){run.t+=dt;const j=Math.floor(run.t/.17);if(j!==run.k){run.k=j;const b=B.find(b=>b.k===j);if(b&&j<show)b.vj=-Math.sqrt(vh)*9}if(j>show+16){run.t=0;run.k=-1}}
  B.forEach(b=>{
    const p=clamp(0,1,lat.g*2.2-b.k/show*1.15),tv=clamp(.02,1,b.ms/260)*(1-Math.pow(1-p,3));
    if(calm){b.x=b.k;b.v=tv}else{b.vx+=((b.k-b.x)*62-b.vx*14)*dt;b.x+=b.vx*dt;b.vv+=((tv-b.v)*70-b.vv*13)*dt;b.v+=b.vv*dt;b.vj+=(-b.j*260-b.vj*15)*dt;b.j+=b.vj*dt}
    const x=side+pitch*(b.x+.5),in_=clamp(0,1,p*2.4),out=clamp(0,1,(show-.4-b.x)*2),a=in_*out,i=bar[clamp(0,LV-1,Math.round(b.v*(LV-1)))];
    if(a>0&&ready(i)){const X=x-sw*.5,Y=ground-sh*SPR.foot+oy,c=SPR.h*SPR.foot,up=Math.min(0,b.j);g.globalCompositeOperation='lighter';g.globalAlpha=a;
      g.drawImage(i,0,0,SPR.w,c,X,Y+up,sw,c*k);g.drawImage(i,0,c,SPR.w,SPR.h-c,X,Y+c*k-up*.8,sw,(SPR.h-c)*k);
      const glow=clamp(0,.5,-b.j/26);if(glow>.02){g.globalAlpha=a*glow;g.drawImage(i,0,0,SPR.w,c,X,Y+up,sw,c*k)}
      g.globalAlpha=1;g.globalCompositeOperation='source-over'}
    b.e.style.transform=`translate3d(${x.toFixed(1)}px,${(ground-full*k+Math.min(0,b.j)+oy-6).toFixed(1)}px,0) translateY(-100%)`;
    b.e.style.opacity=mode==='lat'||S.ph>3.6?a.toFixed(2):0;const r=Math.round(b.v*260);const q=Math.abs(r-b.ms)<3?b.ms:r;if(q!==b.seen){b.seen=q;b.b.textContent=q}
  });
}
/* ---------- the forwarding line: labels sit on the footage ---------- */
const AT=tall?[[.108,.508],[.487,.461],[.742,.412]]:[[.0625,.594],[.4455,.492],[.7455,.353]],lines=$('.line');
const lb=[['你家',''],['香港 HKT','入口'],['洛杉矶','落地']].map(([a,c])=>{const e=document.createElement('p');e.innerHTML=a+(c?`<small>${c}</small>`:'');lines.append(e);return e});
function placeLine(){const[x,y,w,h]=box(tall?810:1920,tall?1440:1080,1.022,tall?.465:.475),dy=tall?vh*.07:0;lb.forEach((e,i)=>{e.style.transform=`translate3d(${(x+w*AT[i][0]-mouse.x*vw*.018).toFixed(1)}px,${(y+dy+h*AT[i][1]-mouse.y*vh*.018).toFixed(1)}px,0) translateY(-100%)`})}

/* ---------- layers of the opening: the object, three cities, the gauges ---------- */
const shade=(top,bot)=>{let q=g.createLinearGradient(0,0,0,vh);q.addColorStop(0,`rgba(4,6,4,${top})`);q.addColorStop(.42,'rgba(4,6,4,0)');q.addColorStop(.6,'rgba(4,6,4,0)');q.addColorStop(1,`rgba(4,6,4,${bot})`);g.fillStyle=q;g.fillRect(0,0,vw,vh)};
/* the close-up of the lights is bright: hold it back behind the install headline */
const getH=$('#get h2'),veil=k=>{if(k<=0)return;const q=tall?g.createLinearGradient(0,vh,0,0):g.createLinearGradient(0,0,vw,0);q.addColorStop(0,`rgba(20,52,22,${.97*k})`);q.addColorStop(.55,`rgba(20,52,22,${.86*k})`);q.addColorStop(1,`rgba(20,52,22,${.76*k})`);g.globalCompositeOperation='multiply';g.fillStyle=q;g.fillRect(0,0,vw,vh);g.globalCompositeOperation='source-over'};
function layer(i,t,oy,dt){
  if(i===0){const[Z,FX]=aim();g.fillStyle='#030503';g.fillRect(0,oy,vw,vh);const k=clamp(0,1,S.fly*14);if(k>0&&!seq(fly,S.fly,Z,FX)&&k>=1)paint(hero.still,Z,1,FX);if(k<1)paint(frameOf(hero),S.zoom*Z,1-k,FX);skyEdge(Z);if(S.dark>0){g.globalAlpha=S.dark;g.fillStyle='#030503';g.fillRect(0,0,vw,vh);g.globalAlpha=1}}
  else if(i<4){g.fillStyle='#030503';g.fillRect(0,oy,vw,vh);paint(city[i-1].b,1.34-.2*t,1,...focus[i-1],oy);shade(.62,.6)}
  else{g.fillStyle='#030503';g.fillRect(0,oy,vw,vh);paint(plate.b,1,.5,.5,.5,oy);drawBars(dt,oy)}
}
function open(dt){
  const p=clamp(0,4,S.ph),i=Math.floor(p),f=p-i;
  layer(i,.5+f*.5,-(f*f)*vh*.1,dt);if(f<=0)return;
  g.fillStyle=`rgba(0,0,0,${.45*f})`;g.fillRect(0,0,vw,vh);
  const n=small()?4:6;g.save();g.beginPath();for(let c=0;c<n;c++){let e=clamp(0,1,f*1.8-c/(n-1)*.8);e=e*e*(3-2*e);if(e>0)g.rect(Math.floor(c*vw/n),vh*(1-e),Math.ceil(vw/n)+1,vh*e+1)}g.clip();layer(i+1,f*.5,(1-f)*vh*.16,dt);g.restore();
}
let last=performance.now();
function frame(now){
  const dt=Math.min(.033,(now-last)/1000);last=now;mouse.x+=(mouse.tx-mouse.x)*.06;mouse.y+=(mouse.ty-mouse.y)*.06;
  play(hero,mode==='open'&&S.ph<1&&S.fly<.08);play(line,mode==='line');if(mode==='none')return;
  g.setTransform(dpr,0,0,dpr,0,0);
  if(mode==='open')open(dt);else if(mode==='lat')layer(4,1,0,dt);
  else if(mode==='line'){g.fillStyle='#000';g.fillRect(0,0,vw,vh);paint(frameOf(line),1,1,tall?.465:.475,.5,tall?vh*.07:0);placeLine()}
  else{g.fillStyle='#030503';g.fillRect(0,0,vw,vh);seq(end,E.p,1);shade(.35,.72*E.p);veil(clamp(0,1,(getH.getBoundingClientRect().bottom/vh+.08)/.22))}
  noise();
}
gsap.ticker.add(()=>frame(performance.now()));
if(calm){S.zoom=1;S.dark=0}else{gsap.to(S,{zoom:1,duration:3.2,ease:'expo.out'});gsap.to(S,{dark:0,duration:1.4,ease:'power2.out',delay:.1})}

/* ---------- scroll ---------- */
let lenis;if(!calm){lenis=new Lenis({lerp:.095,anchors:true});lenis.on('scroll',ScrollTrigger.update);gsap.ticker.add(t=>lenis.raf(t*1000));gsap.ticker.lagSmoothing(0)}
const nav=$('#nav');let py=0;
ScrollTrigger.create({start:0,end:'max',onUpdate:s=>{const y=s.scroll();if(Math.abs(y-py)>6){nav.classList.toggle('up',y>py&&y>200);py=y}}});
const zone=(el,a,b,on,off)=>ScrollTrigger.create({trigger:el,start:a,end:b,onToggle:s=>s.isActive?on():off&&off()});
const setMode=()=>{const r=q=>$(q).getBoundingClientRect(),h=innerHeight;
  mode=r('#open').bottom>h*.02&&S.ph<3.999?'open':r('#watch').top>1?'lat':r('#watch').bottom<h-1&&r('.p2').top>1?'line':r('#get').top<h?'end':'none'};
gsap.ticker.add(setMode);
zone('.p2','top 40px','bottom 40px',()=>nav.classList.add('u'),()=>nav.classList.remove('u'));let onWatch=false;
ScrollTrigger.create({trigger:'#watch',start:'top bottom',once:true,onEnter:()=>end.load()});

const digits=[...$$('.odo i')];digits.forEach(i=>i.textContent=Array.from({length:20},(_,k)=>k%10).join('\n'));
{
  const say=new SplitText('.say',{type:'chars,lines',mask:'lines'}),nm=$$('.names b');
  gsap.set(nm,{yPercent:105});gsap.set(digits,{y:0});
  const tl=gsap.timeline({defaults:{ease:'none'},scrollTrigger:{trigger:'#open',start:'top top',end:'bottom bottom',scrub:calm?true:.6}});
  tl.to('.hero h1',{yPercent:-60,autoAlpha:0,duration:.7,ease:'power1.in'},.15).to('.lead',{y:-60,autoAlpha:0,duration:.55},.1)
    .to(S,{fly:.36,duration:1.8,ease:'power1.inOut'},0).to(S,{fly:.52,duration:1.3},1.8).to(S,{fly:1,duration:1.45,ease:'power1.in'},3.1)
    .set('.say',{visibility:'visible'},1.3).from(say.chars,{yPercent:110,duration:.5,stagger:.035,ease:'power3.out'},1.35)
    .to(say.chars,{yPercent:-110,duration:.4,stagger:.02,ease:'power2.in'},2.5)
    .to(S,{ph:1,duration:.95},4.15).set('.city',{visibility:'visible'},4.2)
    .from('.odo,.from',{y:'60vh',duration:.75,ease:'power3.out'},4.4)
    .fromTo(digits[0],{y:'0em'},{y:'-1em',duration:.75,ease:'power2.out'},4.45).fromTo(digits[1],{y:'0em'},{y:'-7em',duration:.75,ease:'power2.out'},4.45)
    .to(nm[0],{yPercent:0,duration:.5,ease:'power3.out'},4.65)
    .to(S,{ph:2,duration:1},5.9).to(nm[0],{yPercent:-105,duration:.45,ease:'power2.in'},5.9).to(nm[1],{yPercent:0,duration:.5,ease:'power3.out'},6.35)
    .to(digits[0],{y:'-3em',duration:.8,ease:'power2.inOut'},6.05).to(digits[1],{y:'-11em',duration:.8,ease:'power2.inOut'},6.05)
    .to(S,{ph:3,duration:1},7.7).to(nm[1],{yPercent:-105,duration:.45,ease:'power2.in'},7.7).to(nm[2],{yPercent:0,duration:.5,ease:'power3.out'},8.15)
    .to(digits[0],{y:'-7em',duration:.8,ease:'power2.inOut'},7.85).to(digits[1],{y:'-17em',duration:.8,ease:'power2.inOut'},7.85)
    .to('.city',{yPercent:-18,autoAlpha:0,duration:.6,ease:'power1.in'},9.5).to(S,{ph:4,duration:.9},9.5);
}
gsap.to(lat,{g:1,ease:'none',scrollTrigger:{trigger:'#lat',start:'top 30%',end:'top -45%',scrub:calm?true:.8}});

/* the product, seen through the mark */
const win=$('.win'),img=$('.win img'),P=[[1,4],[5,4],[5,7],[11,7],[11,1],[15,1],[15,12],[11,12],[11,10],[5,10],[5,15],[1,15]];
const Q={k:0,up:0,f:0};
function drawWin(){
  nav.classList.toggle('v',onWatch&&Q.k>.8);
  const w=innerWidth,h=innerHeight,m=w<761,s0=m?w*.056:Math.min(h*.052,w*.036),s=s0*Math.pow(m?46:40,Q.k),cx0=m?w*.5:w*.74,cy0=m?h*.62:h*.5,e=Math.min(1,Q.k*1.25),cx=cx0+(w/2-cx0)*e,cy=cy0+(h/2-cy0)*e,lift=(1-Q.up)*3;
  win.style.clipPath=Q.k>=1?'none':`polygon(${P.map(([x,y])=>`${(cx+(x-8)*s).toFixed(1)}px ${(cy+(y+(x>=11&&y!==7&&y!==10?lift:0)-8.5)*s).toFixed(1)}px`)})`;
  const iw=Math.max(w,h*1.6),ih=iw*.625,A=[[m?.21:.5,m?.5:h/2/ih,1,.5,.5],[.16,.2,1.75,.68,.42],[.725,.69,1.62,.68,.5],[.83,.2,1.75,.68,.42]].map(a=>m?[a[0],a[1],a[2]*(a[2]>1?.66:1),.5,a[2]>1?.28:.5]:a),i=Math.min(2,Math.floor(Q.f)),t=Q.f-i;
  const g=A[i].map((v,k)=>v+(A[i+1][k]-v)*t),z=g[2]*(1+(1-Q.k)*.12);
  img.style.width=iw+'px';img.style.transform=`translate(${g[3]*w-g[0]*iw*z}px,${g[4]*h-g[1]*ih*z}px) scale(${z})`;
}
const nt=$$('.notes div'),wt=gsap.timeline({defaults:{ease:'none'},onUpdate:drawWin,scrollTrigger:{trigger:'#watch',start:'top 60%',end:'bottom bottom',scrub:calm?true:.6,onRefresh:drawWin}});
wt.to(Q,{up:1,duration:.5,ease:'back.out(2)'},.55).to(Q,{k:1,duration:1.5,ease:'power2.in'},1.15).to('.watch .big',{autoAlpha:0,duration:.3},2.1)
  .to(Q,{f:1,duration:.9,ease:'power2.inOut'},2.95).fromTo('.notes',innerWidth<761?{yPercent:101,y:0,x:0}:{xPercent:-101,x:0},{xPercent:0,yPercent:0,duration:.8,ease:'power2.out'},2.95)
  .fromTo(nt[0],{opacity:0,yPercent:-30},{opacity:1,yPercent:innerWidth<761?0:-50,duration:.35},3.45).to(nt[0],{opacity:0,yPercent:-80,duration:.3},4.5)
  .to(Q,{f:2,duration:.8,ease:'power2.inOut'},4.5).fromTo(nt[1],{opacity:0,yPercent:-20},{opacity:1,yPercent:innerWidth<761?0:-50,duration:.35},4.95).to(nt[1],{opacity:0,yPercent:-80,duration:.3},6)
  .to(Q,{f:3,duration:.8,ease:'power2.inOut'},6).fromTo(nt[2],{opacity:0,yPercent:-20},{opacity:1,yPercent:innerWidth<761?0:-50,duration:.35},6.45).to({},{duration:.7});
drawWin();addEventListener('resize',drawWin);zone('#watch','top 40px','bottom 40px',()=>{onWatch=true;drawWin()},()=>{onWatch=false;drawWin()});

/* stepped edges: a field climbs in like stairs, and lifts away like stairs */
const steps=(el,trig,inn,out)=>{const o={a:inn?1:0,b:0},f=()=>{const a=o.a*innerWidth*.16,b=o.b*innerWidth*.16;
    el.style.clipPath=o.a<.001&&o.b<.001?'none':`polygon(0 ${a}px,33.33% ${a}px,33.33% ${a/2}px,66.66% ${a/2}px,66.66% 0,100% 0,100% calc(100% - ${b}px),66.66% calc(100% - ${b}px),66.66% calc(100% - ${b/2}px),33.33% calc(100% - ${b/2}px),33.33% 100%,0 100%)`};f();
  if(inn)gsap.to(o,{a:0,ease:'power1.in',onUpdate:f,scrollTrigger:{trigger:trig,start:'top bottom',end:'top top',scrub:true}});
  if(out)gsap.to(o,{b:1,ease:'power1.out',onUpdate:f,scrollTrigger:{trigger:trig,start:'bottom bottom',end:'bottom top',scrub:true}})};
steps($('.watch .stage'),'#watch',1,1);steps($('.p2'),'.p2',1,0);steps($('.p3'),'.p3',1,1);
gsap.fromTo('.p2 .field',{scale:1,filter:'brightness(1)'},{scale:.94,filter:'brightness(.6)',ease:'none',scrollTrigger:{trigger:'.p3',start:'top bottom',end:'top top',scrub:true}});
if(!calm)gsap.from(lb,{autoAlpha:0,duration:.6,stagger:.16,ease:'power2.out',scrollTrigger:{trigger:'#do',start:'top 40%'}});

ScrollTrigger.create({trigger:'.p3',start:'top top',end:'max',onToggle:t=>{$('.p2').style.visibility=t.isActive?'hidden':''}});
/* panes */
if(!calm){
  gsap.fromTo('.p2 img',{yPercent:12},{yPercent:-14,ease:'none',scrollTrigger:{trigger:'.p2',start:'top bottom',end:'bottom top',scrub:true}});
  gsap.from('.msgs li',{autoAlpha:0,x:90,scale:.94,duration:.7,stagger:.28,ease:'back.out(1.5)',scrollTrigger:{trigger:'.p3',start:'top 30%'}});
  gsap.from('#cmd span',{clipPath:'inset(0 100% 0 0)',duration:.7,stagger:.32,ease:'steps(26)',scrollTrigger:{trigger:'.code',start:'top 72%'}});
  $$('[data-split]').forEach(h=>{const s=new SplitText(h,{type:'lines,chars',mask:'lines'});gsap.from(s.chars,{yPercent:112,rotate:5,duration:.95,stagger:.035,ease:'expo.out',scrollTrigger:{trigger:h.closest('.pane,.stage')||h,start:h.closest('.pane,.stage')?'top 45%':'top 82%'}})});
  const h1=new SplitText('h1',{type:'lines,chars',mask:'lines'});gsap.set('h1',{visibility:'visible'});gsap.from(h1.chars,{yPercent:115,rotate:7,duration:1.3,stagger:.06,delay:.25,ease:'expo.out'});gsap.from('[data-fade]',{autoAlpha:0,y:26,duration:1,stagger:.12,delay:.9,ease:'expo.out'});gsap.from('.nav>*',{y:-30,autoAlpha:0,duration:.9,stagger:.06,delay:.7,ease:'expo.out',clearProps:'all'});
}
/* the camera pulls back to the whole mark for the close */
gsap.to(E,{p:1,ease:'none',scrollTrigger:{trigger:'#get',start:'top 90%',endTrigger:'.end',end:'bottom bottom',scrub:calm?true:.6}});
document.fonts.ready.then(()=>ScrollTrigger.refresh());
