// Ambient life of the city: fish, a crab, and music notes over the mermaids at rest.
// The clock is supplied by the city, so pause and speed stay shared.
window.createCityWildlife=function(sheet,W,H){
 const random=(a,b)=>a+Math.random()*(b-a),clamp=(n,a,b)=>Math.max(a,Math.min(b,n));
 const zones=[{x:1540,y:450,rx:870,ry:115},{x:220,y:1160,rx:100,ry:740},{x:2850,y:1120,rx:100,ry:700}];
 function destination(zone){const angle=random(0,Math.PI*2),radius=Math.sqrt(Math.random());return [zone.x+Math.cos(angle)*zone.rx*radius,zone.y+Math.sin(angle)*zone.ry*radius];}
 const fish=Array.from({length:15},(_,i)=>{const zone=zones[i<5?0:i<10?1:2],point=destination(zone);return {zone,x:point[0],y:point[1],target:destination(zone),speed:random(28,56),width:random(50,78),kind:i%3,phase:random(0,Math.PI*2),right:1,turn:1};});
 const floor=[[330,1980],[600,1960],[860,1970],[1100,1950],[1260,1958]];
 function floorY(x){let i=1;while(i<floor.length-1&&x>floor[i][0])i++;const a=floor[i-1],b=floor[i],t=(x-a[0])/(b[0]-a[0]);return a[1]+(b[1]-a[1])*t;}
 const crab={x:720,y:floorY(720),target:1120,wait:0,moving:false,direction:1};
 function tick(dt){
  for(const f of fish){let dx=f.target[0]-f.x,dy=f.target[1]-f.y,d=Math.hypot(dx,dy);if(d<10){f.target=destination(f.zone);dx=f.target[0]-f.x;dy=f.target[1]-f.y;d=Math.hypot(dx,dy);}const step=Math.min(d,f.speed*dt);f.x+=dx/d*step;f.y+=dy/d*step;if(Math.abs(dx)>3)f.right=dx>0?1:-1;f.turn+=clamp(f.right-f.turn,-dt*2.4,dt*2.4);}
  crab.wait=Math.max(0,crab.wait-dt);crab.moving=crab.wait===0;
  if(crab.moving){const dx=crab.target-crab.x;crab.direction=dx>=0?1:-1;crab.x+=crab.direction*Math.min(Math.abs(dx),25*dt);if(Math.abs(dx)<2){crab.wait=random(1,3);crab.target=random(floor[0][0],floor.at(-1)[0]);crab.moving=false;}}
  crab.y=floorY(crab.x);
 }
 function drawFish(g,time){for(const f of fish){const r=sheet.rects[f.kind],scale=f.width/r.w;g.save();g.translate(f.x,f.y+Math.sin(time*2+f.phase)*2);g.rotate(Math.sin(time*3+f.phase)*.035);g.scale(f.turn,1);g.globalAlpha=.87;g.drawImage(sheet.image,r.x,r.y,r.w,r.h,-f.width/2,-r.h*scale/2,f.width,r.h*scale);g.restore();}}
 function drawCrab(g,time){const r=sheet.rects[3],width=92,scale=width/r.w;g.save();g.translate(crab.x,crab.y);g.fillStyle='rgba(8,45,56,.25)';g.beginPath();g.ellipse(0,0,29,5,0,0,Math.PI*2);g.fill();g.rotate(crab.moving?Math.sin(time*12)*.025:0);const step=crab.moving?Math.sin(time*12)*1.1:0;g.drawImage(sheet.image,r.x,r.y,r.w,r.h,-width/2,-r.h*scale+step,width,r.h*scale);g.restore();}
 return {tick,drawFish,drawCrab,status:()=>({fish:fish.map(f=>({x:f.x,y:f.y})),crab:{x:crab.x,y:crab.y,groundY:floorY(crab.x),moving:crab.moving}})};
};
window.drawCityMusic=function(g,actors,time,FACE){
 for(const a of actors){if(a.state!=='leisure'||a.index>4)continue;const r=a.leisureSheet.rects[Math.floor((time+a.index*.31)*5)%8],height=r.h*FACE/a.leisureFace,head=a.rest[1]-height*.85;
  for(let k=0;k<3;k++){const age=(time*.5+k/3+a.index*.17)%1;g.save();g.globalAlpha=Math.sin(Math.PI*age)*.9;g.translate(a.rest[0]+Math.sin(age*3.8+k+a.index)*13,head-10-age*63);g.rotate(Math.sin(age*3+k)*.13);g.font='bold 27px "Segoe UI Symbol",system-ui';g.textAlign='center';g.strokeStyle='rgba(9,43,62,.75)';g.lineWidth=3;g.strokeText(k%2?'♫':'♪',0,0);g.fillStyle=a.color;g.fillText(k%2?'♫':'♪',0,0);g.restore();}
 }
};
