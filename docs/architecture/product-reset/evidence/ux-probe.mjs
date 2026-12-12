import {randomBytes} from 'node:crypto';
import { createRequire } from 'node:module';
import { writeFile } from 'node:fs/promises';
import { performance } from 'node:perf_hooks';
const require=createRequire(process.cwd()+'/apps/web/package.json');
const {chromium,expect}=require('@playwright/test');
const out=process.cwd()+'/artifacts/product-reset';
const browser=await chromium.launch({channel:'msedge',headless:true});
const context=await browser.newContext({viewport:{width:1365,height:900}});
const page=await context.newPage();
page.setDefaultTimeout(5000);
const records=[];const errors=[];const blocked=[];const started=performance.now();
let interactions=0;
await context.route('**/*',async route=>{
 const url=new URL(route.request().url());
 if(!['127.0.0.1','localhost'].includes(url.hostname)){blocked.push(url.origin);await route.abort();return;}
 await route.continue();
});
page.on('pageerror',e=>errors.push(e.message));
const click=async locator=>{await locator.click();interactions++;};
const record=(check,status,observed)=>records.push({check,status,observed,elapsed_seconds:Number(((performance.now()-started)/1000).toFixed(2))});
try{
 await page.goto('http://127.0.0.1:3100');
 await expect(page.getByRole('heading',{name:'Sign in',exact:true})).toBeVisible();
 record('platform_sign_in','PASS','Real unmocked backend, local test-mode sign-in; no model or OAuth credentials.');
 await click(page.getByRole('button',{name:'New here? Create an account'}));
 await page.getByLabel('Work email').fill('p0-review@example.test');interactions++;
 await page.getByLabel('Password',{exact:true}).fill(randomBytes(24).toString('base64url'));interactions++;
 await click(page.getByRole('button',{name:'Create account',exact:true}));
 await expect(page.getByRole('heading',{name:/Create a workspace|What can I help with/})).toBeVisible({timeout:15000});
 const workspaceForm=await page.getByRole('heading',{name:'Create a workspace',exact:true}).isVisible();
 if(workspaceForm){
  record('mandatory_workspace_name','PASS','Observed mandatory workspace naming before chat; product friction, not a runtime failure.');
  await page.getByLabel('Workspace name').fill('P0 review workspace');interactions++;
  await click(page.getByRole('button',{name:'Create workspace',exact:true}));
 }
 await expect(page.getByRole('button',{name:'New chat',exact:true})).toBeVisible({timeout:15000});
 record('fresh_account_workspace','PASS',{workspace_name_form_required:workspaceForm});
 await expect(page.getByRole('heading',{name:'What can I help with?'})).toBeVisible();
 await expect(page.getByLabel('Chat context')).toHaveCount(1);
 record('first_screen', 'PASS',{clicks_and_field_entries:interactions,visible_buttons:await page.getByRole('button').allTextContents(),text:(await page.locator('main').innerText()).slice(0,1800)});
 await page.screenshot({path:out+'/fresh-home.png'});
 await page.getByPlaceholder('Ask anything').fill('Explain how to investigate a failing CI pipeline.');interactions++;
 await click(page.getByRole('button',{name:'Send',exact:true}));
 await expect(page.locator('.chat-message.assistant')).toHaveCount(1,{timeout:20000});
 record('general_question_without_project','PASS',{response:await page.locator('.chat-message.assistant').innerText(),model_label:await page.locator('.conversation-composer').innerText(),meaningful_live_model_result:'NOT_RUN',interactions});
 await page.reload();
 await expect(page.locator('.chat-message.assistant')).toHaveCount(1);
 record('conversation_reload','PASS','Synthetic general conversation retained across reload.');
 await click(page.getByRole('button',{name:'Connectors',exact:true}).first());
 await expect(page.getByRole('button',{name:'Discover',exact:true})).toBeVisible();
 await click(page.getByRole('button',{name:'Discover',exact:true}));
 await expect(page.getByPlaceholder('Search connectors')).toBeVisible();
 const tiles=await page.locator('.app-tile').allTextContents();
 record('connector_directory','PASS',{tiles});
 await page.screenshot({path:out+'/connector-discovery.png',fullPage:true});
 await click(page.getByRole('button',{name:'Connect GitHub',exact:true}));
 await expect(page.getByRole('heading',{name:/GitHub/}).last()).toBeVisible();
 record('github_start_without_registration','PASS',{visible_state:(await page.locator('.connections-view').innerText()).slice(0,1800),live_consent:'NOT_RUN'});
 await click(page.getByRole('button',{name:'Projects',exact:true}));
 await expect(page.getByRole('heading',{name:'Add a project',exact:true})).toBeVisible();
 record('projects_empty','PASS',{text:await page.locator('.workspace-page').innerText(),repository_import:'NOT_RUN: external requests prohibited'});
 await click(page.locator('summary[aria-label="Account"]'));
 await click(page.getByRole('button',{name:'Settings',exact:true}));
 await expect(page.getByLabel('Appearance')).toBeVisible();
 await page.getByLabel('Appearance').selectOption('dark');interactions++;
 await page.reload();await expect(page.getByLabel('Appearance')).toHaveValue('dark');
 record('settings_theme_persistence','PASS',{text:(await page.locator('.workspace-page').innerText()).slice(0,2200)});
 await page.screenshot({path:out+'/settings-dark.png',fullPage:true});
 await click(page.getByRole('button',{name:'New chat',exact:true}));
 await page.setViewportSize({width:390,height:844});
 const overflow=await page.evaluate(()=>({width:innerWidth,scrollWidth:document.documentElement.scrollWidth}));
 await expect(page.getByPlaceholder('Ask anything')).toBeVisible();
 record('small_viewport',overflow.scrollWidth<=overflow.width?'PASS':'FAIL',overflow);
 await page.screenshot({path:out+'/mobile-home.png',fullPage:true});
 await page.setViewportSize({width:1365,height:900});
 await page.reload();await expect(page.getByRole('button',{name:'New chat',exact:true})).toBeVisible();
 await page.keyboard.press('Tab');
 record('keyboard_first_tab','PASS',{focused_name:await page.locator(':focus').innerText(),tag:await page.locator(':focus').evaluate(e=>e.tagName)});
 await context.clearCookies();await page.reload();
 await expect(page.getByRole('heading',{name:'Sign in',exact:true})).toBeVisible();
 record('expired_credential_return','PASS','Missing session returns to sign-in. Simulated loss, not wall-clock expiry.');
}catch(error){record('probe_execution','FAIL',{error:error.message,visible_state:(await page.locator('body').innerText()).slice(0,2500)});process.exitCode=1;}
finally{
 await writeFile(out+'/ux-observations.json',JSON.stringify({classification:'LOCALLY_VERIFIED_REAL_APP_SYNTHETIC_ACCOUNT_NO_MODEL',records,errors,blocked_external_origins:blocked,interaction_count:interactions,meaningful_real_model_time:'NOT_RUN',limitations:['No live provider consent/import/model call','Proposal and worker journey reused from R1.2; not rerun','No axe installation or WCAG certification','Native journey historical R1.2, not rerun']},null,2)+'\n');
 await browser.close();
 console.log(JSON.stringify({checks:records.map(r=>({check:r.check,status:r.status})),page_errors:errors.length}));
}
