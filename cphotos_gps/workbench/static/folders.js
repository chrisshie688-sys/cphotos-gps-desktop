'use strict';
// Pure metadata navigation: never loads thumbnails or expands all folder levels.
const FolderBrowser = {
  // Writable photos with no location and none waiting to be written.
  missing(folder){return Math.max(0,(folder.camera_count||0)-(folder.gps_count||0)-(folder.pending_count||0));},
  coverage(folder){return folder.camera_count?Math.round(folder.gps_count/folder.camera_count*100):null;},
  parts(path){return path==='.'?[]:path.split(/[\\/]/).filter(Boolean);},
  parent(current){
    if(!current||current.folder==='.')return null;
    const parts=this.parts(current.folder);parts.pop();
    return {...current,folder:parts.join('/')||'.'};
  },
  children(folders,current){
    const nodes=new Map(),prefix=current?this.parts(current.folder):[];
    for(const f of folders){
      const parts=this.parts(f.folder);
      if(current&&(f.root_id!==current.root_id||prefix.some((p,i)=>p!==parts[i])||parts.length<=prefix.length))continue;
      const path=current?parts.slice(0,prefix.length+1).join('/'):'.';
      const id=current?path:String(f.root_id);
      if(!nodes.has(id))nodes.set(id,{root_id:f.root_id,label:f.label,folder:path,
        name:current?parts[prefix.length]:f.label,count:0,camera_count:0,gps_count:0,pending_count:0,own_count:0});
      const node=nodes.get(id);node.count+=f.count;node.camera_count+=f.camera_count??f.count;node.gps_count+=f.gps_count;node.pending_count+=f.pending_count||0;
      if(f.folder===path)node.own_count+=f.count;
    }
    return [...nodes.values()].sort((a,b)=>a.name.localeCompare(b.name,'zh-Hant',{numeric:true}));
  }
};
if(typeof module!=='undefined')module.exports=FolderBrowser;
