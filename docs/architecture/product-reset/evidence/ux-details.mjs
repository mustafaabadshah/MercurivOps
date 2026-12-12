import {randomBytes} from 'node:crypto';
import {createRequire} from 'node:module';
import {writeFile} from 'node:fs/promises';
const require=createRequire(process.cwd()+'/apps/web/package.json');
const {chromium,expect}=require('@playwright/test');
const browser=await chromium.launch({channel:'msedge',headless:true});
const context=await browser.newContext({viewport:{width:1280,height:800}});
const page=await context.newPage();page.setDefaultTimeout(5000);
const results=[];
await context.route('**/*',route=>new URL(route.request().url()).hostname==='127.0.0.1'?route.continue():route.abort());
try{
 const headers={Origin:'http://127.0.0.1:3100'};
 let response=await context.request.post('http://127.0.0.1:8100/api/v1/auth/register',{headers,data:{email:'p0-details@example.test',password:randomBytes(24).toString('base64url')}});
 expect(response.ok()).toBeTruthy();
 response=await context.request.post('http://127.0.0.1:8100/api/v1/workspaces',{headers,data:{name:'P0 details'}});
 expect(response.ok()).toBeTruthy();
 await page.goto('http://127.0.0.1:3100/?view=integrations');
 await page.getByRole('button',{name:'Connect GitHub',exact:true}).click();
 await expect(page.getByText(/platform administrator registers/)).toBeVisible();
 expect(await page.getByRole('button',{name:'Continue to GitHub',exact:true}).count()).toBe(0);
 results.push({check:'unconfigured_github_settled',status:'PASS',observed:'Registration unavailable text is shown and Continue to GitHub is absent.'});
 await page.screenshot({path:process.cwd()+'/artifacts/product-reset/github-unavailable.png'});
 await page.locator('summary[aria-label="Account"]').click();
 await page.getByRole('button',{name:'Settings',exact:true}).click();
 await page.locator('summary[aria-label="Model settings"]').click();
 await expect(page.getByText('Local evidence',{exact:true}).first()).toBeVisible();
 results.push({check:'model_setup_disclosure',status:'PASS',observed:(await page.locator('.workspace-page').innerText()).slice(0,3200)});
 await page.getByLabel('Appearance').selectOption('light');
 const styles=await page.locator('.workspace-page').evaluate(e=>{const s=getComputedStyle(e);return {foreground:s.color,background:s.backgroundColor};});
 results.push({check:'theme_computed_style_sample',status:'PASS',observed:styles,contrast_certified:false});
 await page.getByRole('button',{name:'New chat',exact:true}).click();
 await page.evaluate(()=>document.documentElement.style.zoom='200%');
 await expect(page.getByPlaceholder('Ask anything')).toBeVisible();
 const dimensions=await page.evaluate(()=>({width:innerWidth,scrollWidth:document.documentElement.scrollWidth}));
 results.push({check:'css_zoom_200_sample',status:dimensions.scrollWidth<=dimensions.width?'PASS':'FAIL',observed:dimensions,limitation:'CSS zoom sample; not full browser/assistive technology conformance.'});
}catch(e){results.push({check:'details_probe',status:'FAIL',observed:e.message});process.exitCode=1;}
finally{await writeFile(process.cwd()+'/artifacts/product-reset/ux-details.json',JSON.stringify({classification:'LOCALLY_VERIFIED_SYNTHETIC_ACCOUNT',results},null,2)+'\n');await browser.close();console.log(JSON.stringify(results.map(r=>({check:r.check,status:r.status}))));}
