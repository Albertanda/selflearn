"use client";
import {useEffect, useRef, useState} from "react";
import type {DocumentFusionSegment, DocumentFusionView, FusionChange} from "@/lib/subject-document-pairs";

type Entry = {change: FusionChange; identity: string; previous: string; original: string; base?: {document:string; alignment:string|null; fusion:string}};
type Draft = {writer?:string; version: string; baseRevision: string; updatedAt?:number; entries: Record<string, Entry>};
const empty = (): Draft => ({version:"",baseRevision:"",entries:{}});
let database: Promise<IDBDatabase> | undefined;
// Session storage survives reloads. A duplicated tab can inherit a copy, so
// distinguish live owners before allowing it to write to the same branch.
let writerPromise: Promise<string> | undefined;
function tabWriter(): Promise<string> {
  if (writerPromise) return writerPromise;
  const key = "selflearn-fusion-draft-writer";
  const previous = sessionStorage.getItem(key) || crypto.randomUUID();
  writerPromise = new Promise<string>((resolve,reject)=>{
    function claim(id:string) {
      void navigator.locks.request("fusion-writer:"+id,{ifAvailable:true},lock=>{
        if(!lock){claim(crypto.randomUUID());return;}
        sessionStorage.setItem(key,id);
        resolve(id);
        return new Promise<void>(release=>window.addEventListener("pagehide",()=>{
          writerPromise=undefined;
          release();
        },{once:true}));
      }).catch(reject);
    }
    if(navigator.locks)claim(previous);
    else resolve(crypto.randomUUID());
  });
  return writerPromise;
}
function openDB() {
  if (!database) database = new Promise<IDBDatabase>((resolve,reject)=>{
    const req=indexedDB.open("selflearn-fusion-drafts",1);
    req.onupgradeneeded=()=>req.result.createObjectStore("drafts");
    req.onsuccess=()=>resolve(req.result);
    req.onerror=()=>{database=undefined;reject(req.error);};
  });
  return database;
}
async function read(key:string): Promise<Draft | undefined> {
  const db=await openDB();
  return new Promise((resolve,reject)=>{
    const req=db.transaction("drafts").objectStore("drafts").get(key);
    req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);
  });
}
async function branches(scope:string) {
  const db=await openDB();
  const keys=await new Promise<IDBValidKey[]>((resolve,reject)=>{
    const req=db.transaction("drafts").objectStore("drafts").getAllKeys();
    req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);
  });
  const rows=await Promise.all(keys.filter((k):k is string=>typeof k==="string" && (k===scope || k.startsWith(scope+":")))
    .map(async key=>({key,draft:await read(key)})));
  return rows.filter(row=>row.draft && Object.keys(row.draft.entries).length>0)
    .map(row=>({key:row.key,count:Object.keys(row.draft!.entries).length,time:row.draft!.updatedAt ?? 0}));
}

async function write(key:string, expected:string, draft:Draft, fork:string): Promise<string> {
  const db=await openDB();
  return new Promise((resolve,reject)=>{
    const tx=db.transaction("drafts","readwrite"), store=tx.objectStore("drafts");
    const req=store.get(key);
    let actual=key;
    req.onsuccess=()=>{
      const existing: Draft | undefined = req.result;
      const otherOwner = existing?.writer && existing.writer !== draft.writer && Object.keys(existing.entries).length>0;
      if ((existing?.version ?? "")!==expected || otherOwner) actual=fork;
      store.put(draft,actual);
    };
    tx.oncomplete=()=>resolve(actual);tx.onabort=()=>reject(tx.error);
  });
}

function identity(segment:DocumentFusionSegment) {
  return JSON.stringify([segment.sources,segment.region_links,segment.candidates.map(c=>[c.candidate_id,c.source_signature,c.image_crop_hash])]);
}
export function matchesEntry(entry:Entry, segment?:DocumentFusionSegment) {
  if (!segment || (entry.previous !== JSON.stringify(segment.selection) && !alreadyApplied(entry.change, segment))) return false;
  if (entry.identity === identity(segment)) return true;
  // An additive reading can arrive while this browser is closed. Preserve the
  // draft only when every original candidate and source still matches exactly.
  try {
    const [sources, regions, previous] = JSON.parse(entry.identity);
    if (!Array.isArray(previous) || JSON.stringify(sources) !== JSON.stringify(segment.sources)
        || JSON.stringify(regions) !== JSON.stringify(segment.region_links)) return false;
    const ids = new Set(previous.map((row: [string, string, string | null]) => row[0]));
    const retained = segment.candidates.filter(c => ids.has(c.candidate_id));
    return segment.candidates.every(c => ids.has(c.candidate_id) || c.method === "cached_ocr")
      && JSON.stringify(previous) === JSON.stringify(retained.map(c => [c.candidate_id,c.source_signature,c.image_crop_hash]));
  } catch {
    return false;
  }
}
export function alreadyApplied(change:FusionChange, segment:DocumentFusionSegment) {
  if(change.action==="revoke")return !segment.selection;
  if(change.action==="edit")return segment.selection?.decision==="user_edited" && segment.selection.text===change.text;
  return segment.selection?.decision==="user_selected" && !!segment.selection.source_candidate_ids.includes(change.candidate_id);
}

export default function useFusionDraft(subject:string,documentId:string) {
  const scope=JSON.stringify([subject,documentId]);
  const [draft,setDraft]=useState<Draft>(empty);
  const [ready,setReady]=useState(false),[unsafe,setUnsafe]=useState(false),[forked,setForked]=useState(false);
  const [alternatives,setAlternatives]=useState<{key:string;count:number;time:number}[]>([]);
  const writer=useRef("");
  const [storageError,setStorageError]=useState(false);
  const current=useRef(draft), key=useRef(scope), persisted=useRef(""), chain=useRef(Promise.resolve()), mounted=useRef(true);
  useEffect(()=>{
    let active=true;mounted.current=true;
    (async()=>{
      try {
        writer.current=await tabWriter();
        key.current=sessionStorage.getItem("fusion:"+scope) || scope;
        const saved=await read(key.current);
        const others=await branches(scope);
        if(active)setAlternatives(others.filter(row=>row.key!==key.current));
        if(active && saved){current.current=saved;persisted.current=saved.version;setDraft(saved);}
      } catch {if(active)setStorageError(true);}
      if(active)setReady(true);
    })();
    return ()=>{active=false;mounted.current=false;};
  },[scope]);
  useEffect(()=>{
    if(!unsafe)return;
    const warn=(e:BeforeUnloadEvent)=>{e.preventDefault();e.returnValue="";};
    window.addEventListener("beforeunload",warn);return ()=>window.removeEventListener("beforeunload",warn);
  },[unsafe]);
  function commit(entries:Record<string,Entry>,baseRevision:string) {
    const next={entries,baseRevision,writer:writer.current,updatedAt:Date.now(),version:crypto.randomUUID()};
    current.current=next;setDraft(next);setUnsafe(true);
    chain.current=chain.current.then(async()=>{
      const actual=await write(key.current,persisted.current,next,scope+":"+crypto.randomUUID());
      if(actual!==key.current){key.current=actual;sessionStorage.setItem("fusion:"+scope,actual);if(mounted.current){setForked(true);setAlternatives((await branches(scope)).filter(row=>row.key!==actual));}}
      persisted.current=next.version;
      if(mounted.current && next===current.current){setUnsafe(false);setStorageError(false);}
    }).catch(()=>{if(mounted.current){setUnsafe(Object.keys(current.current.entries).length>0);setStorageError(true);}});
  }
  function drop(ids:string[],rev:string) {
    const entries={...current.current.entries};
    for(const id of ids)delete entries[id];
    commit(entries,rev);
  }
  function stage(change:FusionChange,segment:DocumentFusionSegment,view:DocumentFusionView) {
    const entries={...current.current.entries};
    if(alreadyApplied(change,segment))delete entries[segment.segment_id];
    else entries[segment.segment_id]={change, identity:identity(segment),previous:JSON.stringify(segment.selection),
      base:{document:view.document_revision,alignment:view.alignment_revision,fusion:view.fusion_revision},
      original:change.action==="select"?segment.candidates.find(c=>c.candidate_id===change.candidate_id)?.text ?? "":change.action==="edit"?change.text:""};
    commit(entries,view.fusion_revision);
  }
  async function switchDraft(other:string) {
    if(unsafe || !alternatives.some(row=>row.key===other))return;
    setReady(false);
    try {
      await chain.current;
      const saved=await read(other);
      if(!saved || !mounted.current)return;
      sessionStorage.setItem("fusion:"+scope,other);
      key.current=other;persisted.current=saved.version;current.current=saved;setDraft(saved);
      setAlternatives((await branches(scope)).filter(row=>row.key!==other));
    } catch {if(mounted.current)setUnsafe(true);}
    finally {if(mounted.current)setReady(true);}
  }
  return {draft,ready,unsafe,storageError,forked,stage,drop,alternatives,switchDraft};
}
