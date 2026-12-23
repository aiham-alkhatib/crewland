// Alpha-only layout detection of a leisure sheet (column by column). No image is edited, and an unsafe crop stops the scene.
window.cityLeisureSheet=function(image,cols,rows){
 const probe=document.createElement('canvas');probe.width=image.naturalWidth;probe.height=image.naturalHeight;const c=probe.getContext('2d',{willReadFrequently:true});c.drawImage(image,0,0);const w=probe.width,h=probe.height,d=c.getImageData(0,0,w,h).data;
 const solid=(x,y)=>d[(y*w+x)*4+3]>200;
 function gap(expected,radius,vertical,start,end){const runs=[];let run=null;for(let z=Math.max(1,Math.floor(expected-radius));z<=Math.min((vertical?w:h)-2,Math.ceil(expected+radius));z++){let used=false;for(let q=start;q<end;q++)if(vertical?solid(z,q):solid(q,z)){used=true;break;}if(!used){if(!run)run=[z,z];else run[1]=z;}else if(run){runs.push(run);run=null;}}if(run)runs.push(run);runs.sort((a,b)=>(b[1]-b[0])-(a[1]-a[0])||Math.abs((a[0]+a[1])/2-expected)-Math.abs((b[0]+b[1])/2-expected));if(!runs.length)throw Error('Frames overlap; the crop stopped to keep the figure whole.');return Math.round((runs[0][0]+runs[0][1])/2);}
 if(!d.some((v,i)=>i%4===3&&v===0))throw Error('The sheet needs a transparent background.');
 for(let y=0;y<h;y++)if(solid(0,y)||solid(w-1,y))throw Error('A figure is cut at the edge of the sheet.');
 for(let x=0;x<w;x++)if(solid(x,0)||solid(x,h-1))throw Error('A figure is cut at the edge of the sheet.');
 const xs=[0];for(let k=1;k<cols;k++)xs.push(gap(w*k/cols,w/(cols*4),true,0,h));xs.push(w);const cells=Array.from({length:rows},()=>[]);
 for(let k=0;k<cols;k++){const ys=[0];for(let r=1;r<rows;r++)ys.push(gap(h*r/rows,h/(rows*5),false,xs[k],xs[k+1]));ys.push(h);for(let r=0;r<rows;r++){let left=w,top=h,right=0,bottom=0;for(let y=ys[r];y<ys[r+1];y++)for(let x=xs[k];x<xs[k+1];x++)if(d[(y*w+x)*4+3]>10){left=Math.min(left,x);top=Math.min(top,y);right=Math.max(right,x);bottom=Math.max(bottom,y);}if(left>right)throw Error('An empty frame.');cells[r][k]={x:left,y:top,w:right-left+1,h:bottom-top+1};}}const rects=cells.flat();
 return {image,rects,width:Math.max(...rects.map(r=>r.w)),height:Math.max(...rects.map(r=>r.h))};
};
