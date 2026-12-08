const {chromium}=require('playwright');
const {createServer}=require('node:http');
const assert=require('node:assert/strict');

async function audit(page) {
  await page.addScriptTag({path:require.resolve('axe-core/axe.min.js')});
  const results=await page.evaluate(()=>axe.run(document,{runOnly:['button-name','label','color-contrast','focus-order-semantics']}));
  return {violations:results.violations.map(rule=>({rule:rule.id,targets:rule.nodes.map(node=>node.target)})),
    manual:results.incomplete.map(rule=>rule.id)};
}

(async()=>{
  const target=process.argv[2];
  if(target && !/^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?([/?#]|$)/.test(target)) throw Error('Only local previews are supported');
  const browser=await chromium.launch({channel:'msedge'});
  let server;
  try {
    const page=await browser.newPage();
    if(!target){
      server=createServer((req,res)=>res.end('<button class="bad"></button><input><button id="first">First</button><button id="next">Next</button><p style="color:#eee;background:white">Low contrast</p>'));
      await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
    }
    await page.goto(target || `http://127.0.0.1:${server.address().port}`);
    const result=await audit(page);
    if(!target){
      for(const rule of ['label','color-contrast','button-name']) assert(result.violations.some(item=>item.rule===rule),rule);
      await page.locator('#first').focus();await page.keyboard.press('Tab');assert(await page.locator('#next').evaluate(el=>el===document.activeElement));
    } else {
      const focus=[];
      for(let step=0;step<12;step++) {await page.keyboard.press('Tab');focus.push(await page.evaluate(()=>({tag:document.activeElement.tagName,id:document.activeElement.id})));}
      console.log(JSON.stringify({...result,tab_sequence:focus},null,2)); if(result.violations.length) process.exitCode=1;
    }
  } finally {await browser.close(); if(server) server.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
