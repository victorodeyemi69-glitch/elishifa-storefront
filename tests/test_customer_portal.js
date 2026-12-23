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
  sourceLine('const DASHBOARD_ITEMS='),
  `let dashboardView='overview';`,
  `function t(key){return key==='logout'?'Sign out':key}`,
  `function esc(value=''){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}`,
  sourceFunction('initialsFor'),
  sourceFunction('dashboardAvatar'),
  sourceFunction('customerDashboardMarkup'),
  `globalThis.testApi={DASHBOARD_ITEMS,customerDashboardMarkup};`
].join('\n');

const context = vm.createContext({Intl, Object, String, Number, Set, console});
vm.runInContext(runtime, context, {filename:'customer-portal-source.js'});
const api = context.testApi;

const expectedViews = ['overview','profile','orders','transactions','documents','notifications','settings','help'];
assert.deepEqual(Array.from(api.DASHBOARD_ITEMS, ([view]) => view), expectedViews);
const testCustomer = {id:1,name:'Test Customer',first_name:'Test',last_name:'Customer',email:'customer@example.test'};
const dashboard = api.customerDashboardMarkup({user:testCustomer,unread_notifications:2});
for (const [view,label] of api.DASHBOARD_ITEMS) {
  assert.ok(dashboard.includes(`data-dashboard-view="${view}"`), `Navigation item missing for ${view}`);
  assert.ok(dashboard.includes(label), `Navigation label missing for ${view}`);
}
assert.ok(dashboard.includes('aria-label="Customer dashboard"'), 'Dashboard navigation needs an accessible label');
assert.ok(dashboard.includes('id="dashboard-mobile-toggle"'), 'Mobile navigation toggle is missing');
assert.ok(dashboard.includes('id="dashboard-logout"'), 'Logout action is missing');
assert.ok(dashboard.includes('<em>2</em>'), 'Unread notification count is missing');
assert.ok(dashboard.includes('Welcome back, Test'), 'Dashboard greeting is missing');
assert.ok(styles.includes('.dashboard-mobile-toggle'), 'Mobile dashboard toggle styles are missing');
assert.ok(styles.includes('mobile-menu-open'), 'Responsive mobile dashboard menu styles are missing');
assertCssDelimiters(styles);
for (const selector of ['.customer-dashboard-layout','.dashboard-sidebar','.dashboard-nav-item','.dashboard-stat-grid','.dashboard-stat-card','.profile-page-grid','.dashboard-mobile-toggle']) {
  assert.ok(styles.includes(selector), `Dashboard stylesheet selector is missing: ${selector}`);
}
assert.ok(styles.includes('@media(max-width:1100px)'), 'Tablet dashboard styles are missing');
assert.ok(styles.includes('@media(max-width:820px)'), 'Mobile dashboard styles are missing');
process.stdout.write('Customer dashboard navigation and responsive styles passed.\n');
