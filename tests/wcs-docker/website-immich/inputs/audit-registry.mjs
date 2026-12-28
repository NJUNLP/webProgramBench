import 'reflect-metadata';
import { RequestMethod } from '@nestjs/common';
import { PATH_METADATA, METHOD_METADATA } from '@nestjs/common/constants.js';
import { controllers } from './dist/controllers/index.js';
import { excludePaths } from './dist/constants.js';
const result=[];
const list=(x)=>Array.isArray(x)?x:[x];
for(const c of controllers){
  for(const action of Object.getOwnPropertyNames(c.prototype)){
    if(action==='constructor')continue;
    const fn=c.prototype[action];
    const suffix=Reflect.getMetadata(PATH_METADATA,fn);
    if(suffix===undefined)continue;
    for(const root of list(Reflect.getMetadata(PATH_METADATA,c))){
      for(const tail of list(suffix)){
        let path='/'+[root,tail].flatMap(x=>x.split('/')).filter(Boolean).join('/');
        if(!excludePaths.includes(path))path='/api'+path;
        result.push({path,methods:[RequestMethod[Reflect.getMetadata(METHOD_METADATA,fn)]],controller:c.name,action});
      }
    }
  }
}
process.stdout.write(JSON.stringify(result));
