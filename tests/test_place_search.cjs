const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../cphotos_gps/workbench/static/app.js'), 'utf8');
const start = source.indexOf('function renderSearchMap(pos)');
const end = source.indexOf('function matchExample(p)', start);
assert.ok(start >= 0 && end > start);

function element() {
  return {
    children: [], textContent: '', disabled: false, dataset: {}, hidden: false,
    replaceChildren() { this.children = []; this.textContent = ''; },
    append(child) { this.children.push(child); },
    removeAttribute(name) { delete this[name]; },
    querySelector(selector) { return selector === 'button' ? this.children.find(child => child.type === 'button') : null; },
  };
}

const nodes = Object.fromEntries(['#place-search', '#search-results', '#search-button', '#destination', '#destination-detail', '#google-attribution', '#destination-card', '#destination-coordinates', '#clear-destination', '#apply-feedback', '#search-feedback', '#search-map', '#search-map-section', '#search-map-open', '#search-map-caption'].map(id => [id, element()]));
const focused = [];
const map = {
  clearPosition() {},
  focus(lat, lon) { focused.push([lat, lon]); },
  setPosition() { throw new Error('A broad road result must not set a destination'); },
};
const requests = [];
const context = vm.createContext({
  state: { destination: { latitude: 1, longitude: 1, label: 'old' }, provider: 'free' },
  map, searchCache: new Map(), searchTime: 0, searchVersion: 0,
  GalleryFilter: require('../cphotos_gps/workbench/static/gallery.js'),
  $: id => nodes[id], controls() {}, error() {}, async refreshGoogleUsage() {}, renderGoogleUsage() {},
  document: { createElement: () => element() },
  URLSearchParams, Date, Number, Map, Promise,
  setTimeout: callback => callback(),
  async api(path, payload) {
    assert.equal(path, '/api/geocode/search');
    assert.equal(payload.query, '臺中市某路');
    return { results: [{ latitude: 24.1, longitude: 120.6, label: '臺中市某路', granularity: 'PREMISE' }] };
  },
  async fetch(url) {
    const parsed = new URL(url);
    requests.push(parsed);
    const q = parsed.searchParams.get('q');
    return { ok: true, async json() {
      return q === '臺中市西屯區臺灣大道3段'
        ? [{ lat: '24.17', lon: '120.66', display_name: '臺灣大道三段, 西屯區, 臺中市' }]
        : [];
    } };
  },
});
vm.runInContext(source.slice(start, end), context);

(async () => {
  assert.equal(context.withoutVillage('臺中市西屯區惠來里臺灣大道3段99號'), '臺中市西屯區臺灣大道3段99號');
  assert.equal(context.withoutVillage('臺中市中區臺灣大道1段1號'), null);
  assert.equal(context.broaderAddressQuery('臺中市西屯區惠來里臺灣大道3段99號'), '臺中市西屯區臺灣大道3段');
  assert.equal(context.broaderAddressQuery('臺中市政府'), null);
  assert.equal(context.isTaiwanQuery('臺中市政府'), true);
  assert.equal(context.isTaiwanQuery('Hallstatt'), false);

  nodes['#place-search'].value = '臺中市西屯區惠來里臺灣大道3段99號';
  await context.search({ preventDefault() {} });
  assert.deepEqual(requests.map(url => url.searchParams.get('q')), [
    '臺中市西屯區惠來里臺灣大道3段99號',
    '臺中市西屯區臺灣大道3段99號',
    '臺中市西屯區臺灣大道3段',
  ]);
  assert.ok(requests.every(url => url.searchParams.get('countrycodes') === 'tw'));
  assert.equal(context.state.destination, null);
  const result = nodes['#search-results'].querySelector('button');
  assert.ok(result);
  assert.match(result.children[0].textContent, /^附近道路/);
  result.onclick();
  assert.equal(context.state.destination, null);
  assert.deepEqual(focused, [[24.17, 120.66], [24.17, 120.66]]);
  assert.equal(nodes['#destination-detail'].textContent, '請在地圖點選實際位置');

  nodes['#place-search'].value = '臺中市政府';
  await context.search({ preventDefault() {} });
  assert.match(nodes['#search-feedback'].textContent, /找不到地點/);
  assert.equal(nodes['#search-results'].querySelector('button'), undefined);
  assert.equal(context.state.destination, null);
  context.state.provider = 'google';
  nodes['#place-search'].value = '臺中市某路';
  await context.search({ preventDefault() {} });
  assert.equal(nodes['#google-attribution'].hidden, false);
  assert.equal(context.state.destination, null, 'previewing the first search result must not apply it');
  assert.equal(nodes['#search-map-section'].hidden, false, 'Google search must immediately display a map');
  assert.match(nodes['#search-map'].src, /q=24.100000%2C120.600000/);
  const googleResult = nodes['#search-results'].querySelector('button');
  assert.ok(googleResult);
  googleResult.onclick();
  assert.equal(context.state.destination.latitude, 24.1);
  assert.equal(focused.length, 2, 'Google search must not move the OpenStreetMap picker');
  context.clearDestination();
  assert.equal(context.state.destination, null);
  assert.equal(nodes['#destination-coordinates'].hidden, true);
  assert.equal(nodes['#search-map-section'].hidden, true);
  assert.equal(nodes['#search-map'].src, undefined);
  nodes['#place-search'].value = '25.033964,121.564468';
  await context.search({ preventDefault() {} });
  assert.match(nodes['#search-map'].src, /q=25.033964%2C121.564468/);
  assert.equal(nodes['#search-map-section'].hidden, false);
  nodes['#place-search'].value = '91,180';
  await context.search({ preventDefault() {} });
  assert.equal(context.state.destination, null);
  assert.equal(nodes['#search-feedback'].dataset.failed, 'true');
  context.api = async () => { throw new Error('network unavailable'); };
  nodes['#place-search'].value = '臺中市某路';
  await context.search({ preventDefault() {} });
  assert.equal(nodes['#search-feedback'].textContent, 'network unavailable');
  assert.equal(nodes['#search-results'].children.length, 0);
  assert.equal(nodes['#search-button'].disabled, false);
  assert.equal(nodes['#search-button'].textContent, '搜尋');
  console.log('place search: fallback, provider boundaries, clear and error recovery passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
