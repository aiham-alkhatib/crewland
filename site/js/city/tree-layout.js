// Mermaid City layout: the approved pool model. Positions are in pixels of the 1536x1024 art,
// doubled into the 3072x2048 world.
window.cityLayout={background:'art/city/tree-pool.webp',stations:{},world:[3072,2048],faceSize:24,summit:[1536,390]};
const places={
 purple:{home:[305,647],rest:[310,227],seat:[310,180],water:true},
 copper:{home:[545,756],rest:[540,194],seat:[540,165],water:true},
 teal:{home:[402,495],rest:[1005,149],water:false},
 navy:{home:[1135,496],rest:[1240,174],water:false},
 fair:{home:[1230,644],rest:[225,282],water:false},
 scribe:{home:[1015,757],rest:[635,329],water:false},
 pigment:{home:[1110,934],rest:[942,272],water:true},
 mosaic:{home:[400,927],rest:[1180,242],water:true}
};
for(const [key,d]of Object.entries(places)){const home=d.home.map(v=>v*2),rest=d.rest.map(v=>v*2),left=home[0]<1536;window.cityLayout.stations[key]={...d,home,rest,seat:d.seat?.map(v=>v*2),path:[[left?140:2932,home[1]-110],[left?140:2932,440],[left?430:2640,440]]};}
