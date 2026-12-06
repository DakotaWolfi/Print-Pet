'use strict';

function limit(value, low, high) { return Math.max(low, Math.min(high, value)); }

function photoGeometry(options, naturalWidth, naturalHeight) {
 const sideways=options.rotation%180!==0;
 const width=sideways?naturalHeight:naturalWidth, height=sideways?naturalWidth:naturalHeight;
 const w=options.right-options.left,h=options.bottom-options.top;
 const iw=w/options.zoom, ih=h/options.zoom;
 let x=options.left+(w-iw)*options.x,y=options.top+(h-ih)*options.y;
 let innerWidth=iw,innerHeight=ih;
 if(options.fit==='fill'||options.frame_ratio){
  const outputWidth=options.full_width?printableWidth():Math.min(printableWidth(),Number(settings.image_width_dots));
  const target=options.frame_ratio||outputWidth/Number(options.fill_height);
  if(iw*width/(ih*height)>target){
   innerWidth=ih*height*target/width;x+=(iw-innerWidth)*options.x;
  }else{
   innerHeight=iw*width/(target*height);y+=(ih-innerHeight)*options.y;
  }
 }
 return {width,height,w,h,x,y,innerWidth,innerHeight};
}

class PhotoCrop {
 constructor(canvas, settingsForCrop, live, change){
  this.canvas=canvas;
  this.ctx=canvas.getContext('2d');
  this.options=settingsForCrop;
  this.change=change;
  this.live=live;
  this.points=new Map();
  this.ratio='free';
  this.proxy=document.createElement('canvas');
  this.tone=document.createElement('canvas');
  canvas.addEventListener('pointerdown',e=>this.start(e));
  canvas.addEventListener('pointermove',e=>this.move(e));
  for(const kind of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(kind,e=>this.end(e));
  canvas.addEventListener('wheel',e=>{
   if(!this.source)return;
   e.preventDefault();
   this.change({zoom:limit(this.options().zoom+(e.deltaY<0?.15:-.15),1,5)});
  },{passive:false});
 }
 setSource(source,packed=false){
  this.source=source;
  this.packed=packed;
  this.cache=null;
  this.points.clear();
  this.queue();
 }
 queue(){
  if(this.frame===undefined)this.frame=requestAnimationFrame(()=>{this.frame=undefined;this.draw()});
 }
 fit(){
  const {width,height,rotation}=this.layout;
  const source=this.source;
  const scale=Math.min((this.canvas.width-48)/width,(this.canvas.height-48)/height);
  this.layout={width,height,rotation,scale,left:(this.canvas.width-width*scale)/2,top:(this.canvas.height-height*scale)/2};
  const p=this.proxy,o=this.options(),key=[rotation,o.flip_x,o.flip_y].join(',');
  if(this.cache!==key){
   p.width=Math.max(1,Math.round(width*scale));p.height=Math.max(1,Math.round(height*scale));
   const ctx=p.getContext('2d');
   ctx.translate(p.width/2,p.height/2);
   ctx.scale(o.flip_x?-1:1,o.flip_y?-1:1);
   ctx.rotate(rotation*Math.PI/180);
   const sw=(source.naturalWidth||source.width)*scale,sh=(source.naturalHeight||source.height)*scale;
   ctx.drawImage(source,-sw/2,-sh/2,sw,sh);
   if(this.packed){
    const preview=this.packedPreview||=document.createElement('canvas');
    preview.width=p.width;preview.height=p.height;
    const pixels=ctx.getImageData(0,0,p.width,p.height),data=pixels.data;
    for(let i=0;i<data.length;i+=4){data[i+3]=data[i+1];data[i+1]=data[i+2]=data[i]}
    preview.getContext('2d').putImageData(pixels,0,0);
   }
   this.cache=key;
  }
 }
 coordinates(event){
  const b=this.canvas.getBoundingClientRect(),l=this.layout;
  return {x:((event.clientX-b.x)*this.canvas.width/b.width-l.left)/(l.width*l.scale),
          y:((event.clientY-b.y)*this.canvas.height/b.height-l.top)/(l.height*l.scale)};
 }
 distance(){
  const [a,b]=this.points.values();return Math.hypot((a.x-b.x)*this.layout.width,(a.y-b.y)*this.layout.height);
 }
 start(e){
  if(!this.source||!this.layout)return;
  e.preventDefault();this.canvas.setPointerCapture(e.pointerId);
  const point=this.coordinates(e);
  this.points.set(e.pointerId,point);
  const o=this.options();
  if(this.points.size===2){
   this.pinch={distance:this.distance(),zoom:o.zoom};return;
  }
  const tx=22/(this.layout.width*this.layout.scale),ty=22/(this.layout.height*this.layout.scale);
  const sideX=Math.abs(point.x-o.left)<tx?'left':Math.abs(point.x-o.right)<tx?'right':'';
  const sideY=Math.abs(point.y-o.top)<ty?'top':Math.abs(point.y-o.bottom)<ty?'bottom':'';
  const inX=point.x>=o.left-tx&&point.x<=o.right+tx;
  const inY=point.y>=o.top-ty&&point.y<=o.bottom+ty;
  this.drag={start:point,o,sideX:inY?sideX:'',sideY:inX?sideY:'',mode:document.getElementById('crop-tool').value};
  if(!inX||!inY){
   this.drag.sideX='';this.drag.sideY='';this.drag.mode='box';
   const w=o.right-o.left,h=o.bottom-o.top;
   const left=limit(point.x-w/2,0,1-w),top=limit(point.y-h/2,0,1-h);
   this.drag.o={...o,left,right:left+w,top,bottom:top+h};
   this.live({left,right:left+w,top,bottom:top+h});
  }
 }
 move(e){
  if(!this.points.has(e.pointerId))return;
  const p=this.coordinates(e);this.points.set(e.pointerId,p);
  if(this.pinch&&this.points.size>1){
   this.live({zoom:limit(this.pinch.zoom*this.distance()/Math.max(1,this.pinch.distance),1,5)});return;
  }
  if(!this.drag)return;
  const {start,o,sideX,sideY,mode}=this.drag;
  const dx=p.x-start.x,dy=p.y-start.y,w=o.right-o.left,h=o.bottom-o.top;
  if(!sideX&&!sideY){
   if(mode==='photo'){
    const scale=1-1/o.zoom;
    if(scale>.005)this.live({x:limit(o.x-dx/(w*scale),0,1),y:limit(o.y-dy/(h*scale),0,1)});
   }else{
    const left=limit(o.left+dx,0,1-w),top=limit(o.top+dy,0,1-h);
    this.live({left,right:left+w,top,bottom:top+h});
   }
   return;
  }
  let left=o.left,right=o.right,top=o.top,bottom=o.bottom;
  if(sideX==='left')left=limit(left+dx,0,right-.035);
  if(sideX==='right')right=limit(right+dx,left+.035,1);
  if(sideY==='top')top=limit(top+dy,0,bottom-.035);
  if(sideY==='bottom')bottom=limit(bottom+dy,top+.035,1);
  if(this.ratio!=='free'){
   const ratio=Number(this.ratio)*this.layout.height/this.layout.width;
   const pivotX=sideX==='left'?right:left,pivotY=sideY==='top'?bottom:top;
   const maxW=sideX==='left'?pivotX:1-pivotX,maxH=sideY==='top'?pivotY:1-pivotY;
   const wanted=sideX?right-left:(bottom-top)*ratio;
   const nw=Math.min(maxW,maxH*ratio,Math.max(.035,.035*ratio,wanted)),nh=nw/ratio;
   left=sideX==='left'?pivotX-nw:pivotX;right=left+nw;
   top=sideY==='top'?pivotY-nh:pivotY;bottom=top+nh;
  }
  this.live({left,right,top,bottom});
 }
 end(e){
  if(!this.points.delete(e.pointerId))return;
  if(!this.points.size){this.drag=null;this.pinch=null;finishImageGesture()}
  else if(this.pinch){this.drag=null;this.pinch=null}
 }
 preset(value){
  this.ratio=value;
  if(value==='free'||!this.layout)return;
  const ratio=Number(value)*this.layout.height/this.layout.width,w=Math.min(.92,.92*ratio),h=w/ratio;
  this.change({left:(1-w)/2,right:(1+w)/2,top:(1-h)/2,bottom:(1+h)/2,zoom:1,x:.5,y:.5});
 }
 draw(){
  const c=this.canvas,ctx=this.ctx,o=this.options();
  ctx.fillStyle='#111923';ctx.fillRect(0,0,c.width,c.height);
  if(!this.source||!o)return;
  const source=this.source;
  const g=photoGeometry(o,source.naturalWidth||source.width,source.naturalHeight||source.height);
  this.layout={width:g.width,height:g.height,rotation:o.rotation};this.fit();
  const {left,top}=this.layout,p=this.proxy,pw=p.width,ph=p.height;
  ctx.fillStyle='#dfdbce';ctx.fillRect(left,top,pw,ph);
  ctx.drawImage(this.packed?this.packedPreview:p,left,top);
  const x=left+pw*g.x,y=top+ph*g.y,w=pw*g.innerWidth,h=ph*g.innerHeight;
  ctx.fillStyle='#060a13a6';
  ctx.fillRect(left,top,pw,y-top);ctx.fillRect(left,y,x-left,h);
  ctx.fillRect(x+w,y,left+pw-x-w,h);ctx.fillRect(left,y+h,pw,top+ph-y-h);
  if(w>=1&&h>=1){
   this.tone.width=Math.min(320,Math.max(1,Math.round(w)));
   this.tone.height=Math.min(260,Math.max(1,Math.round(h)));
   const tc=this.tone.getContext('2d',{willReadFrequently:true});
   const tw=this.tone.width,th=this.tone.height;
   tc.drawImage(p,pw*g.x,ph*g.y,pw*g.innerWidth,ph*g.innerHeight,0,0,tw,th);
   const pixels=tc.getImageData(0,0,tw,th),data=pixels.data;
   let minimum=255,maximum=0,sum=0;
   for(let i=0;i<data.length;i+=4){
    const distance=this.packed?data[i+2]:255-Math.min(data[i],data[i+1],data[i+2]);
    if(this.packed)data[i+3]=data[i+1];
    if(o.remove_white&&distance<=o.white_tolerance)data[i+3]=0;
    const gray=this.packed?data[i]:Math.round(.299*data[i]+.587*data[i+1]+.114*data[i+2]);
    data[i]=gray;minimum=Math.min(minimum,gray);maximum=Math.max(maximum,gray);sum+=gray;
   }
   const mean=sum/(tw*th);
   for(let i=0;i<data.length;i+=4){
    let gray=o.auto_contrast&&maximum>minimum?(data[i]-minimum)*255/(maximum-minimum):data[i];
    gray=(gray*o.brightness-mean)*o.contrast+mean;
    let corrected=255*Math.pow(limit(gray,0,255)/255,o.gamma);
    if(o.invert)corrected=255-corrected;
    if(o.dither==='none')corrected=corrected>=o.threshold?255:0;
    data[i]=data[i+1]=data[i+2]=corrected;
   }
   tc.putImageData(pixels,0,0);
   ctx.fillStyle='#fff';ctx.fillRect(x,y,w,h);
   ctx.fillStyle='#d0d6db';
   for(let row=0;row*12<h;row++)for(let col=row%2;col*12<w;col+=2)
    ctx.fillRect(x+col*12,y+row*12,Math.min(12,w-col*12),Math.min(12,h-row*12));
   ctx.drawImage(this.tone,x,y,w,h);
  }
  ctx.strokeStyle='#ffd381';ctx.lineWidth=2;ctx.strokeRect(x,y,w,h);
  const bx=left+pw*o.left,by=top+ph*o.top,bw=pw*g.w,bh=ph*g.h;
  if(o.zoom>1||o.fit==='fill'||o.frame_ratio){ctx.setLineDash([6,5]);ctx.strokeRect(bx,by,bw,bh);ctx.setLineDash([])}
  ctx.fillStyle='#ffd381';
  for(const [cx,cy] of [[bx,by],[bx+bw,by],[bx,by+bh],[bx+bw,by+bh]])ctx.fillRect(cx-6,cy-6,12,12);
 }
}
