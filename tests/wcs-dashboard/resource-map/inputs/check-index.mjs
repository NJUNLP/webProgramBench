import assert from 'node:assert/strict';
import { stateRuns, ownerRanges, rangeIndex } from '../../../../packages/wcs-dashboard/web/src/app/allocation-index.ts';

const pool={key:'test',kind:'ip',start:10,end:73};
let seed=731;
const random=()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed;};
const spans=Array.from({length:90},(_,i)=>{const start=random()%100;return {kind:'ip',start,end:start+random()%12,owners:[i%2?'a':'b'],source:'test',label:String(i)};});
const reservations=spans.slice(0,40), occupied=spans.slice(40), original=JSON.stringify(spans);
let checked=0;
for(const kind of ['ip','port'])for(const ledger of [true,false])for(const docker of [true,false])for(const host of [true,false]){
  const runs=stateRuns({...pool,kind},reservations,occupied,{ledger,docker,host});
  assert.equal(runs[0].start,pool.start);assert.equal(runs.at(-1).end,pool.end);
  for(let i=1;i<runs.length;i++){assert.equal(runs[i-1].end+1,runs[i].start);assert.notEqual(runs[i-1].state,runs[i].state);}
  for(let value=pool.start;value<=pool.end;value++){
    const allocated=reservations.some(s=>s.start<=value&&value<=s.end), used=occupied.some(s=>s.start<=value&&value<=s.end);
    const expected=(!ledger&&!allocated)||(!used&&(!docker||(kind==='port'&&!host)))?'unknown':allocated?(used?'occupied':'reserved'):(used?'unmanaged':'free');
    assert.equal(runs[rangeIndex(runs,value)].state,expected);checked++;
  }
}
for(const owner of ['a','b','missing']){
  const ranges=ownerRanges(reservations,occupied,owner);
  for(let value=0;value<=120;value++){
    const index=rangeIndex(ranges,value);
    const found=index>=0&&value<=ranges[index].end;
    assert.equal(found,spans.some(s=>s.owners.includes(owner)&&s.start<=value&&value<=s.end));checked++;
  }
}
assert.deepEqual(ownerRanges(reservations,occupied,''),[]);
assert.equal(JSON.stringify(spans),original);
const huge=stateRuns({kind:'ip',start:0,end:2**32-1},[],[],{ledger:true,docker:true});
assert.deepEqual(huge,[{start:0,end:2**32-1,state:'free'}]);
console.log(JSON.stringify({checked,hugePoolRuns:huge.length}));
