/* Local, read-only NIfTI-1 viewer. No network, external libraries, or clinical orientation claims. */
(function(root,factory){
  const api=factory();
  if(typeof module==="object"&&module.exports)module.exports=api;
  else root.BrainViewer=api;
})(typeof globalThis==="object"?globalThis:this,function(){
  "use strict";
  const MAX_RAW=128*1024*1024,MAX_VOXELS=32*1024*1024;
  const types={2:[1,"getUint8"],4:[2,"getInt16"],8:[4,"getInt32"],16:[4,"getFloat32"],64:[8,"getFloat64"],256:[1,"getInt8"],512:[2,"getUint16"],768:[4,"getUint32"]};

  function orientation(dv,le){
    const unknown={names:["Ось I","Ось J","Ось K"],axes:null};
    const s=dv.getInt16(254,le),q=dv.getInt16(252,le);
    let matrix;
    if(s>0){
      matrix=Array.from({length:3},(_,r)=>Array.from({length:3},(_,i)=>dv.getFloat32(280+r*16+i*4,le)));
    }else if(q>0){
      let b=dv.getFloat32(256,le),c=dv.getFloat32(260,le),d=dv.getFloat32(264,le);
      const n=b*b+c*c+d*d;
      if(!Number.isFinite(n)||n>1.00001)return unknown;
      let a;
      if(n>1-1e-7){const t=Math.sqrt(n);b/=t;c/=t;d/=t;a=0;}
      else a=Math.sqrt(1-n);
      const fac=dv.getFloat32(76,le)<0?-1:1;
      matrix=[[a*a+b*b-c*c-d*d,2*(b*c-a*d),2*(b*d+a*c)*fac],
              [2*(b*c+a*d),a*a+c*c-b*b-d*d,2*(c*d-a*b)*fac],
              [2*(b*d-a*c),2*(c*d+a*b),(a*a+d*d-b*b-c*c)*fac]];
    }else return unknown;
    const dominant=[],signs=[];
    for(let i=0;i<3;i++){
      const v=matrix.map(r=>r[i]),norm=Math.hypot(...v);
      if(!Number.isFinite(norm)||norm<=0)return unknown;
      const abs=v.map(x=>Math.abs(x)/norm),k=abs.indexOf(Math.max(...abs));
      // Require nearly axis-aligned normals, not just the largest component.
      if(abs[k]<.9999||abs.some((x,j)=>j!==k&&x>.0142))return unknown;
      dominant.push(k);signs.push(Math.sign(v[k]));
    }
    if(new Set(dominant).size!==3)return unknown;
    if(s>0&&q>0){
      const qfac=dv.getFloat32(76,le),n=[256,260,264].reduce((sum,p)=>sum+dv.getFloat32(p,le)**2,0);
      if(!Number.isFinite(qfac)||!Number.isFinite(n)||n>1.00001)return unknown;
      let handedness=signs.reduce((p,x)=>p*x,1);
      for(let i=0;i<3;i++)for(let j=i+1;j<3;j++)if(dominant[i]>dominant[j])handedness*=-1;
      if(handedness!==(qfac<0?-1:1))return unknown;
    }
    const names=["Сагиттальная","Корональная","Аксиальная"];
    return {names:dominant.map(k=>names[k]),axes:dominant.map((world,i)=>({world,sign:signs[i]}))};
  }
  function parse(bytes){
    if(!(bytes instanceof Uint8Array)||bytes.byteLength<352||bytes.byteLength>MAX_RAW)throw Error("Неподдерживаемый размер NIfTI.");
    const dv=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    const le=dv.getInt32(0,true)===348;
    if(!le&&dv.getInt32(0,false)!==348)throw Error("Поддерживается только NIfTI-1.");
    if(bytes[344]!==110||bytes[345]!==43||bytes[346]!==49||bytes[347]!==0)throw Error("Требуется однофайловый NIfTI-1.");
    const rank=dv.getInt16(40,le),dims=Array.from({length:7},(_,i)=>dv.getInt16(42+i*2,le));
    if(rank<3||rank>7||dims.slice(0,3).some(n=>n<1||n>1024)||dims.slice(3,rank).some(n=>n!==1))throw Error("Поддерживается один трёхмерный том.");
    const shape=dims.slice(0,3),count=shape.reduce((a,b)=>a*b,1);
    const type=types[dv.getInt16(70,le)],offset=dv.getFloat32(108,le);
    if(!type||dv.getInt16(72,le)!==type[0]*8||!Number.isInteger(offset)||offset<352||count>MAX_VOXELS||offset+count*type[0]>bytes.byteLength)throw Error("Неподдерживаемый тип, размер или неполный том.");
    const spacing=[1,2,3].map(i=>Math.abs(dv.getFloat32(76+i*4,le)));
    const units=bytes[123]&7,unitScale=units===1?1000:units===2?1:units===3?.001:null;
    if(unitScale===null||spacing.some(n=>!Number.isFinite(n)||n<=0))throw Error("Неизвестная пространственная геометрия.");
    const slope=dv.getFloat32(112,le),inter=dv.getFloat32(116,le);
    const scale=slope===0?1:slope,shift=slope===0?0:inter;
    if(!Number.isFinite(scale)||!Number.isFinite(shift))throw Error("Некорректное масштабирование интенсивности.");
    const voxel=spacing.map(n=>n*unitScale);
    if(voxel.some(n=>!Number.isFinite(n)||n<.0001||n>10000))throw Error("Некорректный размер вокселя.");
    const value=(i,j,k)=>dv[type[1]](offset+(i+shape[0]*(j+shape[1]*k))*type[0],le)*scale+shift;
    const sample=[],stride=Math.max(1,Math.floor(count/50000));
    for(let n=0;n<count;n+=stride){const v=dv[type[1]](offset+n*type[0],le)*scale+shift;if(Number.isFinite(v)&&v!==0)sample.push(v);}
    sample.sort((a,b)=>a-b);
    const lo=sample.length?sample[Math.floor((sample.length-1)*.02)]:0,hi=sample.length?sample[Math.ceil((sample.length-1)*.98)]:1;
    const window=[lo,hi>lo?hi:lo+Math.max(1,Math.abs(lo)*.01)];
    if(!window.every(Number.isFinite)||!Number.isFinite(window[1]-window[0]))throw Error("Некорректный диапазон интенсивности.");
    const orient=orientation(dv,le);
    return {shape,voxel,value,window,planeNames:orient.names,orientationAxes:orient.axes};
  }
  async function decodeGzip(blob,signal){
    if(typeof DecompressionStream==="undefined")throw Error("Этот браузер не поддерживает локальную распаковку gzip.");
    const reader=blob.stream().pipeThrough(new DecompressionStream("gzip")).getReader(),chunks=[];
    let size=0;
    try{
      while(true){
        if(signal?.aborted)throw Error("Просмотр отменён.");
        const {done,value}=await reader.read();if(done)break;
        size+=value.byteLength;if(size>MAX_RAW)throw Error("Распакованный том превышает лимит 128 МиБ.");
        chunks.push(value);
      }
    }finally{await reader.cancel().catch(()=>{});}
    if(signal?.aborted)throw Error("Просмотр отменён.");
    const bytes=new Uint8Array(size);let offset=0;
    for(const c of chunks){bytes.set(c,offset);offset+=c.byteLength;}
    return parse(bytes);
  }
  const axes=[[1,2],[0,2],[0,1]];
  // Radiological display: R on screen left in axial/coronal; A left in sagittal.
  // No resampling. Oblique/unknown affines retain index axes without anatomical labels.
  function displayAxes(volume,axis){
    const orient=volume.orientationAxes;
    if(!orient)return {u:axes[axis][0],v:axes[axis][1],flipX:false,flipY:true,edges:null};
    const world=orient[axis].world,uw=world===0?1:0,vw=world===2?1:2;
    const u=orient.findIndex(a=>a.world===uw),v=orient.findIndex(a=>a.world===vw);
    const positive=["R","A","S"],negative=["L","P","I"];
    return {u,v,flipX:orient[u].sign>0,flipY:orient[v].sign>0,
            edges:{left:positive[uw],right:negative[uw],top:positive[vw],bottom:negative[vw]}};
  }
  function geometryText(vol){return vol.shape.join(" × ")+" вокс. · "+vol.voxel.map(v=>Number(v.toPrecision(5))).join(" × ")+" мм";}
  function slice(volume,axis,index,low,high){
    if(!Number.isInteger(axis)||axis<0||axis>2||!Number.isInteger(index)||index<0||index>=volume.shape[axis]||!Number.isFinite(low)||!Number.isFinite(high)||high<=low)throw Error("Некорректные параметры среза.");
    const {u,v,flipX,flipY,edges}=displayAxes(volume,axis),width=volume.shape[u],height=volume.shape[v],rgba=new Uint8ClampedArray(width*height*4),p=[0,0,0];p[axis]=index;
    for(let y=0;y<height;y++)for(let x=0;x<width;x++){
      p[u]=flipX?width-1-x:x;p[v]=flipY?height-1-y:y;
      const val=volume.value(...p),gray=Number.isFinite(val)?Math.round(255*Math.max(0,Math.min(1,(val-low)/(high-low)))):0;
      const n=(x+y*width)*4;rgba[n]=rgba[n+1]=rgba[n+2]=gray;rgba[n+3]=255;
    }
    const ratio=width*volume.voxel[u]/(height*volume.voxel[v]);
    return {width,height,rgba,edges,displayWidth:Math.max(1,Math.round(480*Math.min(1,ratio))),displayHeight:Math.max(1,Math.round(480*Math.min(1,1/ratio)))};
  }
  function mount(host,vol){
    const doc=host.ownerDocument,el=(tag,text)=>{const n=doc.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
    const names=vol.planeNames||["Ось I","Ось J","Ось K"];
    host.classList.add("brain-view-content");
    const nav=el("div");nav.className="brain-plane-tabs";nav.setAttribute("aria-label","Плоскость просмотра");host.append(nav);
    const contrast=el("details");contrast.className="brain-contrast";
    const summary=el("summary","Настроить контраст");contrast.append(summary);
    const rangeText=el("span");rangeText.className="muted brain-contrast-value";
    const controls=el("div");controls.className="brain-window";
    const lowLabel=el("label","Нижний порог"),highLabel=el("label","Верхний порог");
    const low=el("input"),high=el("input");
    for(const n of [low,high]){n.type="number";n.step="any";}
    low.value=String(vol.window[0]);high.value=String(vol.window[1]);lowLabel.append(low);highLabel.append(high);
    const reset=el("button","Сбросить контраст");reset.type="button";controls.append(lowLabel,highLabel,reset);contrast.append(controls);
    const status=el("p");status.setAttribute("role","status");host.append(status);
    const box=el("div");box.className="brain-plane-large";host.append(box);
    const toolbar=el("div");toolbar.className="brain-plane-toolbar";
    const label=el("label"),slider=el("input"),count=el("span");slider.type="range";slider.min="0";label.append(count,slider);
    const full=el("button","На весь экран");full.type="button";full.hidden=typeof host.requestFullscreen!=="function";
    full.addEventListener("click",async()=>{try{if(doc.fullscreenElement===host)await doc.exitFullscreen();else await host.requestFullscreen();}catch(e){status.textContent="Полноэкранный режим недоступен.";}});
    toolbar.append(label,full);box.append(toolbar);
    const canvas=el("canvas"),scratch=el("canvas");canvas.className="brain-large-canvas";
    const frame=el("div");frame.className="brain-image-frame";frame.append(canvas);
    const labels={};for(const side of ["left","right","top","bottom"]){const n=el("span");n.className="brain-edge brain-edge-"+side;n.hidden=true;frame.append(n);labels[side]=n;}box.append(frame);
    const indices=vol.shape.map(n=>Math.floor(n/2)),buttons=[];
    let axis=0;
    function draw(){
      const a=Number(low.value),b=Number(high.value);
      if(low.value===""||high.value===""||!Number.isFinite(a)||!Number.isFinite(b)||b<=a){status.textContent="Верхний порог должен быть больше нижнего.";return;}
      status.textContent="";rangeText.textContent="Контраст "+Number(a.toPrecision(5))+" : "+Number(b.toPrecision(5));
      const index=indices[axis],s=slice(vol,axis,index,a,b);
      for(const side of Object.keys(labels)){labels[side].hidden=!s.edges;labels[side].textContent=s.edges?.[side]||"";}
      count.textContent="Срез "+(index+1)+" / "+vol.shape[axis];
      scratch.width=s.width;scratch.height=s.height;
      scratch.getContext("2d").putImageData(new ImageData(s.rgba,s.width,s.height),0,0);
      // Canvas aspect includes voxel spacing. CSS scales it to available area.
      canvas.width=s.displayWidth;canvas.height=s.displayHeight;
      const ctx=canvas.getContext("2d");ctx.imageSmoothingEnabled=false;ctx.drawImage(scratch,0,0,canvas.width,canvas.height);
    }
    function selectPlane(i){
      axis=i;
      buttons.forEach(({button,index})=>{button.classList.toggle("selected",index===axis);button.setAttribute("aria-pressed",String(index===axis));});
      slider.max=String(vol.shape[axis]-1);slider.value=String(indices[axis]);
      slider.setAttribute("aria-label","Срез "+names[axis]);canvas.setAttribute("aria-label","МРТ: "+names[axis]);
      draw();
    }
    const order=vol.orientationAxes?[0,1,2].map(w=>vol.orientationAxes.findIndex(a=>a.world===w)):[0,1,2];
    for(const i of order){
      const b=el("button",names[i]);b.type="button";b.title="Ось "+"IJK"[i];b.addEventListener("click",()=>selectPlane(i));buttons.push({button:b,index:i});nav.append(b);
    }
    nav.append(rangeText,contrast);
    slider.addEventListener("input",()=>{indices[axis]=Number(slider.value);draw();});
    canvas.addEventListener("wheel",e=>{e.preventDefault();indices[axis]=Math.max(0,Math.min(vol.shape[axis]-1,indices[axis]+Math.sign(e.deltaY)));slider.value=String(indices[axis]);draw();},{passive:false});
    low.addEventListener("change",draw);high.addEventListener("change",draw);reset.addEventListener("click",()=>{low.value=String(vol.window[0]);high.value=String(vol.window[1]);draw();});selectPlane(order[0]);
  }
  return {parse,decodeGzip,slice,mount,geometryText};
});
