'use strict';

const itemTypes = {
 text:'Text', heading:'Heading', pair:'Label / value', rule:'Text divider',
 blank:'Blank line', image:'Image', line:'Horizontal line', vertical:'Vertical line',
 frame:'Frame', separator:'Decorative separator', qr:'QR Code', code128:'Code 128',
 datamatrix:'DataMatrix', ean13:'EAN-13', aztec:'Aztec'
};
const textTypes = new Set(['text','heading','pair']);
const shapeTypes = new Set(['line','vertical','frame','separator']);
const barcodeTypes = new Set(['qr','code128','datamatrix','ean13','aztec']);
const linearTypes = new Set(['code128','ean13']);

function optionList(values) {
 return Object.entries(values).map(([key,label])=>'<option value="'+key+'">'+label+'</option>').join('');
}

function rowField(name, label, control, group) {
 return '<label data-for="'+group+'">'+label+control.replace('%NAME%', name)+'</label>';
}

function numberControl(min, max) {
 return '<input data-item="%NAME%" type="number" min="'+min+'" max="'+max+'">';
}

const checkbox = '<input data-item="%NAME%" type="checkbox">';
const selectControl = values => '<select data-item="%NAME%">'+optionList(values)+'</select>';

function makeRow(item={type:'text'}) {
 const row=document.createElement('div');
 row.className='line-editor';
 row.innerHTML=
  '<div class="two">'+
   rowField('type','Element',selectControl(itemTypes),'all')+
   rowField('label','Label','<input data-item="%NAME%" maxlength="40">','pair')+
  '</div>'+
  rowField('text','Content','<input data-item="%NAME%" maxlength="160">','content')+
  '<div data-for="image" class="image-field"><label>Image file<input type="file" class="item-upload" accept="image/png,image/jpeg,image/webp,image/bmp,image/gif,image/tiff,.tiff,.tif"></label>'+
  '<div class="controls"><button type="button" class="secondary edit-image">Edit image</button></div>'+
  '<img class="item-preview" alt="Thermal image preview" hidden></div>'+
  '<details><summary>Layout and style</summary><div class="field-grid">'+
   rowField('align','Alignment',selectControl({left:'Left',center:'Center',right:'Right'}),'align')+
   rowField('padding','Feed above / below (dots)',numberControl(0,80),'align')+
   rowField('size','Text scale',selectControl({1:'1×',2:'2×',3:'3×'}),'text')+
   rowField('spacing','Line spacing (dots)',numberControl(18,80),'text')+
   rowField('rotation','Text rotation',selectControl({normal:'Normal',90:'90° clockwise',180:'180°'}),'text')+
   rowField('pair_layout','Pair layout',selectControl({inline:'Inline',columns:'Two columns'}),'pair')+
   rowField('bold','Bold',checkbox,'text')+
   rowField('underline','Underline',checkbox,'text')+
   rowField('inverse','Inverse',checkbox,'text')+
   rowField('width','Shape width (%)',numberControl(5,100),'shape-width')+
   rowField('weight','Stroke (dots)',numberControl(1,8),'shape')+
   rowField('height','Shape height (dots)',numberControl(3,320),'shape')+
   rowField('height','Bar height (dots)',numberControl(20,160),'linear')+
   rowField('module','Module size (dots)',numberControl(2,8),'barcode')+
   rowField('ecc','QR error correction',selectControl({L:'L',M:'M',Q:'Q',H:'H'}),'qr')+
   rowField('aztec_ecc','Aztec error correction (%)',numberControl(5,95),'aztec')+
   rowField('hri','Print barcode text',checkbox,'linear')+
  '</div></details>'+
  '<div class="controls"><button class="secondary remove" type="button">Remove</button>'+
  '<button class="secondary up" type="button" aria-label="Move up">↑</button>'+
  '<button class="secondary down" type="button" aria-label="Move down">↓</button></div>';

 const type = row.querySelector('[data-item=type]');
 type.value = item.type;
 row.image = typeof item.image === 'string' && item.image.length <= 131072 ? item.image : '';
 row.fullWidth = item.full_width === true;
 row.resizeToFit = Boolean(row.image);
 function updateFields(initial={}) {
  const t = type.value;
  const linear = linearTypes.has(t);
  const show = new Set(['all',t]);
  if (textTypes.has(t)) show.add('text');
  if (shapeTypes.has(t)) {show.add('shape');if(t!=='vertical')show.add('shape-width')}
  if (barcodeTypes.has(t)) show.add('barcode');
  if (linear) show.add('linear');
  if (show.has('text')||show.has('barcode')) show.add('content');
  if (show.has('content')||show.has('shape')||t==='image') show.add('align');
  for (const field of row.querySelectorAll('[data-for]')) {
   field.hidden = !show.has(field.dataset.for);
   for (const control of field.querySelectorAll('input,select,button')) control.disabled = field.hidden;
  }
  row.querySelector('details').hidden = !show.has('align');
  const defaults = {text:'',label:'',align:t==='image'||show.has('barcode')?'center':'left',padding:0,
   size:1,spacing:30,rotation:'normal',pair_layout:'inline',width:100,weight:2,
   height:linear?56:(t==='frame'||t==='vertical'?48:12),module:linear?2:3,ecc:'M',aztec_ecc:23};
  for (const field of row.querySelectorAll('[data-item]:not([data-item=type])')) {
   const key = field.dataset.item;
   if (field.type==='checkbox') field.checked=initial[key]===true;
   else field.value=initial[key]??defaults[key]??'';
  }
  row.querySelector('.item-upload').value='';
  updateRowImage(row);
 }
 type.onchange=()=>updateFields({text:row.querySelector('[data-item=text]').value,label:row.querySelector('[data-item=label]').value});
 row.querySelector('.item-upload').onchange=e=>{
  const file=e.target.files[0];
  if(file)openImageEditor(row,file);
  e.target.value='';
 };
 row.querySelector('.edit-image').onclick=()=>openImageEditor(row);
 row.querySelector('.remove').onclick=()=>{row.remove();drawCustom()};
 row.querySelector('.up').onclick=()=>{
  if(row.previousElementSibling)row.parentNode.insertBefore(row,row.previousElementSibling);
  drawCustom();
 };
 row.querySelector('.down').onclick=()=>{
  if(row.nextElementSibling)row.parentNode.insertBefore(row.nextElementSibling,row);
  drawCustom();
 };
 $('#lines').appendChild(row);
 updateFields(item);
 return row;
}

function updateRowImage(row) {
 const image = row.querySelector('.item-preview');
 image.hidden = !row.image;
 if (row.image) image.src = 'data:image/png;base64,'+(row.preview||row.image);
 drawCustom();
}

function customData() {
 const d=Object.fromEntries(new FormData($('#custom')));
 d.lines=[...$('#lines').children].map(row=>{
  const block={};
  for(const field of row.querySelectorAll('[data-item]')){
   if(field.closest('[data-for]').hidden && field.dataset.item!=='text' && field.dataset.item!=='label')continue;
   const key=field.dataset.item;
   block[key]=field.type==='checkbox'?field.checked:
    (field.type==='number'||key==='size')?Number(field.value):field.value;
  }
  if(block.type==='image')Object.assign(block,{image:row.image,full_width:row.fullWidth,resize_to_fit:row.resizeToFit});
  return block;
 });
 return d;
}

const imageDefaults={rotation:0,flip_x:false,flip_y:false,left:0,top:0,right:1,bottom:1,
 zoom:1,x:.5,y:.5,brightness:1,contrast:1,gamma:.75,threshold:128,dither:'diffusion',
 invert:false,auto_contrast:true,fit:'original',fill_height:320,align:'center'};

let editing=null;
let liveTimer;
let lastImageRequest=0;

function blobFromPng(encoded) {
 return new Blob([Uint8Array.from(atob(encoded),c=>c.charCodeAt(0))],{type:'image/png'});
}

function openImageEditor(row,replacement) {
 const dialog=$('#image-editor');
 let source;
 try{source=replacement||row.source||(row.image?blobFromPng(row.image):null)}
 catch{return notice('This image could not be read. Choose a replacement image.',true)}
 if(!source)return notice('Choose an image file to edit',true);
 if(source.size>Number(settings.max_image_upload_mib)*1024*1024)
  return notice('Source file exceeds the configured upload limit',true);
 let options={...imageDefaults};
 if(!replacement&&row.source)Object.assign(options,row.imageOptions);
 else if(!replacement&&row.image)Object.assign(options,
  {gamma:1,auto_contrast:false,dither:'none',fit:row.fullWidth?'maximum':'original',
   align:row.querySelector('[data-item=align]').value});
 editing={row,source,options,initial:{...options},past:[],future:[],finished:null,version:0};
 updateImageFields();
 dialog.showModal();
 scheduleImagePreview();
}

function updateImageFields() {
 const form=$('#image-options');
 for(const [key,value] of Object.entries(editing.options)){
  const field=form.elements[key];
  if(!field)continue;
  if(field.type==='checkbox')field.checked=value;else field.value=value;
 }
 $('#rotation-value').textContent=editing.options.rotation+'°';
 $('#fill-height-field').hidden=editing.options.fit!=='fill';
 $('#image-undo').disabled=!editing.past.length;
 $('#image-redo').disabled=!editing.future.length;
}

function changeImage(patch) {
 const next={...editing.options,...patch};
 if(JSON.stringify(editing.options)===JSON.stringify(next))return;
 editing.past.push(editing.options);
 if(editing.past.length>50)editing.past.shift();
 editing.future=[];
 editing.options=next;
 updateImageFields();
 scheduleImagePreview();
}

function imageHistory(from,to) {
 if(!editing[from].length)return;
 editing[to].push(editing.options);
 editing.options=editing[from].pop();
 updateImageFields();
 scheduleImagePreview();
}

function scheduleImagePreview() {
 const current=editing;
 current.version++;
 current.finished=null;
 $('#apply-image').disabled=true;
 $('#thermal-preview').hidden=true;
 $('#image-preview-status').textContent='Updating thermal preview…';
 clearTimeout(liveTimer);
 if(current.controller)current.controller.abort();
 liveTimer=setTimeout(async()=>{
  if(current!==editing)return;
  const version=current.version;
  const opts={...current.options};
  const controller=new AbortController();
  current.controller=controller;
  lastImageRequest=Date.now();
  try{
   const res=await fetch('/api/image/prepare',{method:'POST',
    headers:{'Content-Type':'application/octet-stream','X-FMI-Image-Options':JSON.stringify(opts)},
    body:current.source,signal:controller.signal});
   const data=await responseData(res);
   if(editing!==current||version!==current.version)return;
   if(!data.image||!data.preview||data.image.length>131072)throw Error('Missing thermal preview');
   current.finished=data;
   const preview=$('#thermal-preview');
   const printable=printableWidth();
   preview.src='data:image/png;base64,'+data.preview;
   preview.style.width=(100*data.width/printable)+'%';
   alignPreview(preview,opts.align);
   preview.hidden=false;
   $('#image-preview-status').textContent=data.width+' × '+data.height+' dots on a '+printable+'-dot print area';
   $('#apply-image').disabled=false;
  }catch(err){
   if(editing===current&&version===current.version){
    $('#image-preview-status').textContent=err.message;
    $('#image-retry').hidden=false;
   }
  }
 },Math.max(320,lastImageRequest+1900-Date.now()));
 $('#image-retry').hidden=true;
}

function initImageEditor() {
 const dialog=$('#image-editor');
 // Ignore Enter on slider/number fields. The explicit Apply button commits a preview.
 $('#image-options').onsubmit=e=>e.preventDefault();
 $('#image-options').oninput=e=>{
  const field=e.target;
  if(!field.name)return;
  // Dragging sends live previews. Record a single undo step on release.
  if(field.type==='range'){
   const result={...editing.options,[field.name]:Number(field.value)};
   if(!editing.rangeStart)editing.rangeStart=editing.options;
   editing.options=result;
   scheduleImagePreview();
  }else{
   changeImage({[field.name]:field.type==='checkbox'?field.checked:
    field.type==='number'?Number(field.value):field.value});
  }
 };
 $('#image-options').onchange=e=>{
  if(e.target.type==='range'&&editing.rangeStart){
   editing.past.push(editing.rangeStart);
   if(editing.past.length>50)editing.past.shift();
   editing.rangeStart=null;
   editing.future=[];
   updateImageFields();
  }
 };
 $('#rotate-left').onclick=()=>changeImage({rotation:(editing.options.rotation+270)%360});
 $('#rotate-right').onclick=()=>changeImage({rotation:(editing.options.rotation+90)%360});
 $('#image-undo').onclick=()=>imageHistory('past','future');
 $('#image-redo').onclick=()=>imageHistory('future','past');
 $('#image-reset').onclick=()=>changeImage(editing.initial);
 $('#image-retry').onclick=scheduleImagePreview;
 $('#cancel-image').onclick=()=>dialog.close();
 $('#apply-image').onclick=()=>{
  const {row,source,options,finished}=editing;
  if(!finished)return;
  row.image=finished.image;
  row.preview=finished.preview;
  row.fullWidth=options.fit==='maximum';
  row.resizeToFit=false;
  row.source=source;
  row.imageOptions={...options};
  row.querySelector('[data-item=align]').value=options.align;
  updateRowImage(row);
  dialog.close();
 };
 dialog.onclose=()=>{
  clearTimeout(liveTimer);
  editing?.controller?.abort();
  editing=null;
  const preview=$('#thermal-preview');
  preview.hidden=true;
  preview.removeAttribute('src');
 };
}

function printableWidth() {
 return Number(settings.print_area_dots)-Number(settings.print_margin_left);
}

function alignPreview(element,align) {
 element.style.marginLeft=align==='center'||align==='right'?'auto':'0';
 element.style.marginRight=align==='center'||align==='left'?'auto':'0';
}

const barcodeCache=new Map();
let barcodeTimer;

function barcodePreview(item, target) {
 const key=JSON.stringify([printableWidth(),item]);
 if(!barcodeCache.has(key)){
  if(barcodeCache.size>=50)barcodeCache.delete(barcodeCache.keys().next().value);
  barcodeCache.set(key,api('/api/barcode/preview','POST',item));
 }
 return barcodeCache.get(key).then(data=>{
  const svg=document.createElement('img');
  svg.alt=itemTypes[item.type]+': '+item.text;
  svg.src='data:image/png;base64,'+data.image;
  svg.style.width=(100*data.width/printableWidth())+'%';
  alignPreview(svg,item.align);
  const quiet=(100*data.quiet/printableWidth())+'cqw';
  target.style.paddingInline=quiet;
  target.style.marginBlock=quiet;
  svg.style.width=(100*data.width/(printableWidth()-2*data.quiet))+'%';
  target.replaceChildren(svg);
 }).catch(err=>{
  target.textContent=err.message;
  barcodeCache.delete(key);
 });
}

function drawCustom() {
 const preview=$('#custom-preview');
 if(!preview)return;
 const d=customData(), width=printableWidth();
 $('#preview-width').textContent=width+' printable dots · 80 mm roll';
 preview.style.setProperty('--dot',(100/width)+'cqw');
 preview.style.marginLeft=(100*settings.print_margin_left/512)+'%';
 preview.style.width=(100*width/512)+'%';
 preview.replaceChildren();
 const header=document.createElement('div');
 header.textContent=[d.title||'',d.subtitle||'','--------------------------------'].filter(Boolean).join('\n');
 preview.append(header);
 const barcodeRequests=[];
 for(const [index,item] of d.lines.entries()){
  const block=document.createElement('div');
  const content=document.createElement('div');
  block.style.paddingBlock=(100*(item.padding||0)/width)+'cqw';
  content.style.textAlign=item.align||'left';
  if(item.type==='image'&&item.image){
   const img=document.createElement('img');
   img.src='data:image/png;base64,'+($('#lines').children[index].preview||item.image);
   img.alt='Receipt image';
   const limit = item.full_width ? width : Math.min(width, Number(settings.image_width_dots));
   img.onload=()=>img.style.width=(100*Math.min(img.naturalWidth,limit)/width)+'%';
   alignPreview(img,item.align);
   content.append(img);
  }else if(shapeTypes.has(item.type)){
   const shape=document.createElement('div');
   shape.style.height=(100*item.height/width)+'cqw';
   shape.style.width=item.type==='vertical'?(100*item.weight/width)+'%':item.width+'%';
   const weight=(100*item.weight/width)+'cqw';
   alignPreview(shape,item.align);
   if(item.type==='frame')shape.style.border=weight+' solid black';
   else if(item.type==='vertical')shape.style.background='black';
   else shape.style.background='linear-gradient(black,black) center / 100% '+weight+' no-repeat';
   if(item.type==='separator')shape.style.background='repeating-linear-gradient(90deg,#000 0 '+weight+',transparent 0 calc(3 * '+weight+')) center / 100% '+weight+' no-repeat';
   content.append(shape);
  }else if(barcodeTypes.has(item.type)){
   content.textContent=item.text?itemTypes[item.type]+' preview…':'Enter '+itemTypes[item.type]+' content';
   if(item.text)barcodeRequests.push([item,content]);
  }else{
   let text = item.type==='rule'?'--------------------------------':item.type==='blank'?'\u00a0':
    item.type==='pair'?item.label+': '+item.text:item.type==='heading'?item.text.toUpperCase():
    item.type==='image'?'Choose an image':item.text;
   if(textTypes.has(item.type)){
    content.style.fontSize=(100*20*item.size/width)+'cqw';
    content.style.lineHeight=(100*Math.max(item.spacing,24*item.size)/width)+'cqw';
    content.style.fontWeight=item.bold?'bold':'normal';
    content.style.textDecoration=item.underline?'underline':'none';
    if(item.inverse)content.classList.add('inverse');
    if(item.rotation==='180')content.style.transform='rotate(180deg)';
    if(item.type==='pair'&&item.pair_layout==='columns'){
     content.classList.add('pair-columns');
     for(const value of [item.label,item.text]){
      const span=document.createElement('span');span.textContent=value;content.append(span);
     }
     text=null;
    }else if(item.rotation==='90'){
     for(const char of text){
      const span=document.createElement('span');span.textContent=char===' '?'\u00a0':char;
      span.className='character-rotated';content.append(span);
     }
     text=null;
    }
   }
   if(text!==null)content.textContent=text;
  }
  block.append(content);
  preview.append(block);
 }
 const footer=document.createElement('div');
 footer.textContent='--------------------------------\n'+(d.footer||'');preview.append(footer);
 clearTimeout(barcodeTimer);
 barcodeTimer=setTimeout(async()=>{
  for(const [item,target] of barcodeRequests){
   if(!target.isConnected)return;
   await barcodePreview(item,target);
  }
 },250);
}
