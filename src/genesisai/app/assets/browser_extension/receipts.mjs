// 保留防重放凭据，并限制重复结果缓存；大截图由应用正式图片存储负责。
export class ReceiptCache {
  constructor(maxEntries = 512, maxResultBytes = 64 * 1024) {
    this.entries = new Map(); this.maxEntries = maxEntries; this.maxResultBytes = maxResultBytes;
  }
  async run(message, perform) {
    const error = (code,text,executed=false) => ({type:'result',id:message.id,ok:false,error:{code,message:text,executed}});
    const fingerprint = JSON.stringify(message), prior = this.entries.get(message.id);
    if (prior) return prior.fingerprint === fingerprint ? prior.promise : error('duplicate_call_id','调用编号对应不同内容');
    if (this.entries.size >= this.maxEntries) return error('browser_receipt_limit','本次连接回执达到限额，请结束任务后重新连接');
    const promise = Promise.resolve().then(perform), entry = {fingerprint,promise};
    this.entries.set(message.id,entry);
    promise.then(result => {
      if (new TextEncoder().encode(JSON.stringify(result)).byteLength > this.maxResultBytes)
        entry.promise = Promise.resolve(error('browser_receipt_expired','原操作已完成，大结果请查询会话记录；不会重复执行动作',true));
    }).catch(()=>{});
    return promise;
  }
  clear() { this.entries.clear(); }
}
