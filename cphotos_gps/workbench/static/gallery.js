'use strict';
const GalleryFilter={
  visible(items,filter,hideNonGps,position){
    return items.filter(p=>(!hideNonGps||p.writable)&&(filter==='all'||(filter==='missing'?p.writable&&!position(p):filter==='located'?Boolean(position(p)):p.photo_kind===filter)));
  },
  coordinateMap(lat,lon){
    if(typeof lat!=='number'||typeof lon!=='number'||!Number.isFinite(lat)||!Number.isFinite(lon)||Math.abs(lat)>90||Math.abs(lon)>180)return null;
    const point=`${lat.toFixed(6)},${lon.toFixed(6)}`,query=encodeURIComponent(point);
    return {point,embed:`https://www.google.com/maps?q=${query}&z=16&hl=zh-TW&output=embed`,external:`https://www.google.com/maps/search/?api=1&query=${query}`};
  },
  photoMap(item){return item?.has_gps?this.coordinateMap(item.latitude,item.longitude):null;},
  selection(selected,items){const allowed=new Set(items.map(p=>p.id));return new Set([...selected].filter(id=>allowed.has(id)));},
  manualTargets(items,selected){return items.filter(p=>p.manual_writable&&selected.has(p.id));}
};
if(typeof module!=='undefined')module.exports=GalleryFilter;
