'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const projectRoot = process.env.CUSTOMER_PORTAL_ROOT || path.join(__dirname, '..');
const source = fs.readFileSync(path.join(projectRoot, 'app.js'), 'utf8');
const styles = fs.readFileSync(path.join(projectRoot, 'styles.css'), 'utf8');
function sourceLine(prefix) {
  const line = source.split('\n').find((candidate) => candidate.startsWith(prefix));
  assert.ok(line, `Missing source declaration: ${prefix}`);
  return line;
}
function sourceDeclaration(startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  assert.notEqual(start, -1, `Missing declaration ${startMarker}`);
  const end = source.indexOf(endMarker, start + startMarker.length);
  assert.notEqual(end, -1, `Missing declaration boundary ${endMarker}`);
  return source.slice(start, end).trim();
}
function assertCssDelimiters(css) {
  const stack=[];
  let quote='',comment=false,escape=false;
  for (let i=0;i<css.length;i++) {
    const char=css[i],next=css[i+1];
    if (comment) { if (char==='*'&&next==='/') { comment=false; i++; } continue; }
    if (quote) { if (escape) escape=false; else if (char==='\\') escape=true; else if (char===quote) quote=''; continue; }
    if (char==='/'&&next==='*') { comment=true; i++; continue; }
    if (char==='"'||char==="'") { quote=char; continue; }
    if ('{(['.includes(char)) stack.push(char);
    if ('})]'.includes(char)) {
      const expected={'}':'{',')':'(',']':'['}[char];
      assert.equal(stack.pop(),expected,'CSS delimiters must be balanced');
    }
  }
  assert.equal(comment,false,'CSS comments must close');
  assert.equal(quote,'','CSS strings must close');
  assert.equal(stack.length,0,'CSS delimiters must close');
}
function sourceFunction(name) {
  const start = source.indexOf(`function ${name}(`);
  assert.notEqual(start, -1, `Missing function ${name}`);
  if (name === 'countryFlag') return source.slice(start, source.indexOf('}', start) + 1);
  const next = source.indexOf('\nfunction ', start + 1);
  return source.slice(start, next === -1 ? source.length : next);
}

const runtime = [
  sourceDeclaration('const CUSTOMER_TEXT=', 'const CUSTOMER_SECTIONS='),
  sourceDeclaration('const CUSTOMER_SECTIONS=', 'const COUNTRY_DIAL_CODES='),
  sourceLine('const COUNTRY_DIAL_CODES='),
  `let locale='en';`,
  `const countryNamesEn=new Intl.DisplayNames(['en'],{type:'region'});`,
  `let CUSTOMER_COUNTRIES=[];`,
  sourceFunction('countryFlag'),
  sourceLine('function refreshCustomerCountries()'),
  `refreshCustomerCountries();`,
  sourceFunction('customerText'),
  `function esc(value=''){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}`,
  `function formValues(form){return {...(form.values||{})}}`,
  `function customerNameParts(name){const parts=String(name||'').trim().split(/\\s+/).filter(Boolean);return {first:parts.shift()||'',last:parts.join(' ')}}`,
  `function customerDate(value){return value||'Date not available'}`,
  `function customerStatus(status){return '<span class="status-pill">'+esc(status)+'</span>'}`,
  `function customerOrderAmount(order){return order.total_cents==null?'Request price':'Amount recorded'}`,
  `function customerTrackForm(){return '<section data-order-tracking>Order tracking</section>'}`,
  `function customerInitials(name){return String(name||'C').split(/\\s+/).map(part=>part[0]).join('').toUpperCase()}`,
  `function t(key){return key==='requestPrice'?'Request price':key==='shop'?'Shop':key}`,
  sourceFunction('customerCountry'),
  sourceFunction('countryPickerMarkup'),
  sourceFunction('countryForDial'),
  sourceFunction('renderCountryOptions'),
  sourceFunction('selectCustomerCountry'),
  sourceFunction('bindCountryFields'),
  sourceFunction('customerFormValues'),
  sourceFunction('customerNavMarkup'),
  sourceFunction('customerPageContent'),
  sourceFunction('customerPortalMarkup'),
  `globalThis.testApi={CUSTOMER_SECTIONS,CUSTOMER_COUNTRIES,customerText,countryFlag,countryPickerMarkup,renderCountryOptions,selectCustomerCountry,bindCountryFields,customerFormValues,customerNavMarkup,customerPageContent,customerPortalMarkup};`
].join('\n');

const context = vm.createContext({Intl, Object, String, Number, Set, console});
vm.runInContext(runtime, context, {filename:'customer-portal-source.js'});
const api = context.testApi;

const expectedSections = ['overview','profile','orders','transactions','documents','notifications','settings','support'];
assert.deepEqual(Array.from(api.CUSTOMER_SECTIONS, (section) => section.id), expectedSections);
const testOrder = [{reference:'TEST-ORDER-001',status:'received',created_at:'2026-01-02T00:00:00Z',total_cents:null,currency:'USD'}];
const testCustomer = {id:1,name:'Test Customer',company:'Test Company',email:'customer@example.test',country:'Nigeria',phone:'+234 555'};
const portal = api.customerPortalMarkup(testCustomer, testOrder, api.CUSTOMER_SECTIONS[0]);
for (const section of api.CUSTOMER_SECTIONS) {
  assert.ok(portal.includes(`href="${section.path}"`), `Navigation link missing for ${section.id}`);
  const page = api.customerPageContent(section, testCustomer, testOrder);
  assert.ok(page.includes(`<h2>${api.customerText(section.text)}</h2>`), `Page heading missing for ${section.id}`);
}
assert.ok(portal.includes('data-dashboard-logout'), 'Logout action is missing');
assert.ok(portal.includes('data-dashboard-menu-toggle'), 'Mobile navigation toggle is missing');
const overview=api.customerPageContent(api.CUSTOMER_SECTIONS[0],testCustomer,testOrder);
assert.ok(overview.includes('TEST-ORDER-001'), 'Overview must use supplied customer orders');
assert.ok(overview.includes('<strong>—</strong>'), 'Unavailable transaction totals must not be invented');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[1],testCustomer,testOrder).includes('name="first_name"'), 'Profile first-name field is missing');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[1],testCustomer,testOrder).includes('readonly'), 'Profile email must remain read-only');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[2],testCustomer,testOrder).includes('TEST-ORDER-001'), 'Orders page must use supplied order records');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[3],testCustomer,testOrder).includes('not yet record customer payments'), 'Transactions page must disclose unavailable records');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[4],testCustomer,testOrder).includes('not currently stored'), 'Documents page must disclose unavailable records');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[5],testCustomer,testOrder).includes('not currently stored'), 'Notifications page must disclose unavailable records');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[6],testCustomer,testOrder).includes('not available in this dashboard'), 'Settings page must disclose unavailable password changes');
assert.ok(api.customerPageContent(api.CUSTOMER_SECTIONS[7],testCustomer,testOrder).includes('href="/contact"'), 'Support page must link to the existing support form');

assertCssDelimiters(styles);
for (const selector of ['.customer-dashboard-layout','.dashboard-sidebar','.dashboard-nav-item','.dashboard-stat-grid','.dashboard-stat-card','.profile-page-grid','.country-picker','.country-option']) {
  assert.ok(styles.includes(selector), `Dashboard stylesheet selector is missing: ${selector}`);
}
for (const breakpoint of ['@media(max-width:1100px)','@media(max-width:820px)','@media(max-width:560px)']) {
  assert.ok(styles.includes(breakpoint), `Responsive dashboard breakpoint is missing: ${breakpoint}`);
}

const selectorMarkup = api.countryPickerMarkup('Nigeria','+234 555','test-country');
assert.ok(selectorMarkup.includes('role="combobox"'), 'Country selector must expose a searchable combobox');
assert.ok(selectorMarkup.includes('value="234" selected'), 'Country selection must initialize its calling code');
assert.ok(selectorMarkup.includes('value="555"'), 'Calling code must be separated from the national phone number');

function eventTarget() {
  const listeners = {};
  return {listeners,addEventListener(name,callback){listeners[name]=callback},setAttribute(){}};
}
const search = Object.assign(eventTarget(),{value:'',attributes:{},setAttribute(name,value){this.attributes[name]=value}});
const hiddenCountry = {value:''};
const menu = Object.assign(eventTarget(),{hidden:true,innerHTML:''});
const phoneCode = Object.assign(eventTarget(),{value:'',closest(){return form}});
const phoneNumber = {value:'555'};
const hiddenPhone = {value:'','dataset':{originalPhone:''}};
let picker;
const formFields = {'[data-country-picker]':null,'[data-phone-code]':phoneCode,'[data-phone-number]':phoneNumber,'[data-phone-value]':hiddenPhone};
const form = {values:{},querySelector(selector){return formFields[selector]||null}};
picker = {dataset:{selectedCode:'',selectedName:''},querySelector(selector){return ({'[data-country-search]':search,'[data-country-value]':hiddenCountry,'.country-options':menu})[selector]||null},closest(){return form}};
formFields['[data-country-picker]']=picker;
const container = {dataset:{},querySelectorAll(selector){return selector==='[data-country-picker]'?[picker]:selector==='[data-phone-code]'?[phoneCode]:[]},addEventListener(){}};
api.bindCountryFields(container);
search.value='Niger';
search.listeners.input();
assert.ok(menu.innerHTML.includes('Nigeria'), 'Typing a country name must filter the selector');
assert.ok(menu.innerHTML.includes('🇳🇬'), 'Search results must include country flags');
const nigeriaOption={dataset:{countryCode:'NG'}};
menu.listeners.click({target:{closest(){return nigeriaOption}}});
assert.equal(hiddenCountry.value,'Nigeria');
assert.equal(phoneCode.value,'234');
phoneCode.value='44';
phoneCode.listeners.change();
assert.equal(hiddenCountry.value,'United Kingdom', 'Changing calling code must synchronize the country');
assert.equal(search.value,'United Kingdom');
const submitted=api.customerFormValues(form);
assert.equal(submitted.country,'United Kingdom');
assert.equal(submitted.phone,'+44 555');

process.stdout.write('Customer portal navigation, sections, profile fields, country search, flags, and calling-code synchronization passed.\n');
