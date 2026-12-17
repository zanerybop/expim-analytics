'use strict';

const $ = (id) => document.getElementById(id);
const filters = $('filters'), report = $('report'), statusLine = $('status');
const dialog = $('editor'), movement = $('movement'), save = movement.querySelector('[type=submit]');
const rub = new Intl.NumberFormat('ru-RU', { style: 'currency', currency: 'RUB', minimumFractionDigits: 0, maximumFractionDigits: 2 });
const rate = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
const money = (cents) => rub.format(cents / 100);
const pct = (n) => n == null ? '—' : rate.format(n) + '%';
const day = (s) => s && s.split('-').reverse().join('.');
const channel = (s) => s === 'WB' ? 'Wildberries' : s;
let productNames = new Map(), requestNumber = 0, requestController, kind, lastParams;
const product = (key) => productNames.get(key) || key;

function tag(name, text, cls) {
  const node = document.createElement(name);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function tr(values) {
  const row = tag('tr');
  for (const value of values) {
    const cell = tag('td');
    if (value instanceof Node) cell.append(value);
    else cell.textContent = value;
    row.append(cell);
  }
  return row;
}

function rows(id, values, n, empty) {
  const tbody = $(id);
  if (!values.length) {
    const row = tag('tr'), cell = tag('td', empty, 'empty');
    cell.colSpan = n; row.append(cell); tbody.replaceChildren(row);
  } else tbody.replaceChildren(...values.map(tr));
}

function kpi(title, value, note, negative) {
  const div = tag('article', undefined, 'kpi');
  div.append(tag('h2', title), tag('strong', value, negative ? 'negative' : ''), tag('p', note));
  return div;
}

function options(select, choices, placeholder) {
  const old = select.value;
  select.replaceChildren(...(placeholder ? [new Option(placeholder, '')] : []),
    ...choices.map((p) => new Option(p.name, p.id)));
  if ([...select.options].some(o => o.value === old)) select.value = old;
}

function saleDetail(s) {
  const block = tag('div');
  block.append(tag('span', day(s.date), 'date'));
  const detail = tag('details');
  detail.append(tag('summary', 'Продажа №' + s.id));
  for (const x of s.allocations) {
    detail.append(tag('span',
      'Партия №' + x.receipt_id + ' (' + day(x.date) + '): ' + x.quantity +
      ' × ' + money(x.unit_cost_cents) + ' = ' + money(x.cost_cents), 'layer'));
  }
  detail.append(tag('span', 'Комиссия: ' + money(s.commission_cents) + ' · Логистика: '
    + money(s.logistics_cents) + ' · Реклама: ' + money(s.ads_cents), 'layer'));
  detail.append(tag('span', money(s.revenue_cents) + ' − ' + money(s.cogs_cents)
    + ' − ' + money(s.expenses_cents) + ' = ' + money(s.profit_cents), 'layer'));
  block.append(detail);
  return block;
}

function stockDetail(s) {
  if (!s.layers.length) return product(s.product);
  const detail = tag('details');
  detail.append(tag('summary', product(s.product)));
  for (const x of s.layers) {
    detail.append(tag('span', 'Партия №' + x.receipt_id + ' (' + day(x.date) + '): '
      + x.quantity + ' × ' + money(x.unit_cost_cents) + ' = ' + money(x.value_cents), 'layer'));
  }
  return detail;
}

function show(data) {
  const t = data.totals;
  productNames = new Map(data.options.products.map(p => [p.id, p.name]));
  options($('product-filter'), data.options.products, 'Все товары');
  options($('entry-product'), data.options.products);
  const stockValue = data.stock.reduce((sum, item) => sum + item.value_cents, 0);
  $('kpis').replaceChildren(
    kpi('Выручка', money(t.revenue_cents), t.quantity + ' шт. продано'),
    kpi('Себестоимость FIFO', money(t.cogs_cents), 'Стоимость списанных партий'),
    kpi('Расходы площадок', money(t.expenses_cents), 'Комиссия, логистика, реклама'),
    kpi('Прибыль', money(t.profit_cents), 'Выручка − FIFO − расходы', t.profit_cents < 0),
    kpi('Маржинальность', pct(t.margin_pct), 'Прибыль / выручка', t.margin_pct < 0),
    kpi('Стоимость остатка', money(stockValue), 'Общий склад на ' + day(data.filters.end))
  );
  rows('by-product', data.by_product.map(p => [product(p.product),
    money(p.revenue_cents), tag('strong', money(p.profit_cents), p.profit_cents < 0 ? 'negative' : ''),
    pct(p.margin_pct)]), 4, 'Продаж нет в выбранном периоде.');
  rows('by-platform', data.by_marketplace.map(m => [channel(m.marketplace),
    money(m.commission_cents), money(m.logistics_cents), money(m.ads_cents), money(m.expenses_cents)]),
    5, 'Нет расходов по продажам в выбранном периоде.');
  rows('sales', data.sales.map(s => [saleDetail(s), channel(s.marketplace), product(s.product),
    s.quantity, money(s.revenue_cents), money(s.cogs_cents), money(s.expenses_cents),
    tag('strong', money(s.profit_cents), s.profit_cents < 0 ? 'negative' : '')]),
    8, 'Продаж нет в выбранном периоде.');
  rows('stock', data.stock.map(s => [stockDetail(s), s.quantity, money(s.value_cents)]),
    3, 'Нет остатков на выбранную дату.');
  rows('receipts', data.receipts.map(r => [day(r.date), product(r.product), r.quantity,
    money(r.unit_cost_cents), money(r.quantity * r.unit_cost_cents)]),
    5, 'Поступлений нет в выбранном периоде.');
  report.hidden = false;
}

async function json(url, init) {
  const response = await fetch(url, init);
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload) throw new Error(payload?.error || 'Сервер не вернул данные. Повторите попытку.');
  return payload;
}

async function load(params = new URLSearchParams(new FormData(filters)), prefix = '') {
  if (params.get('start') > params.get('end')) {
    statusLine.classList.add('error');
    statusLine.textContent = 'Начало периода не может быть позже конца.';
    return;
  }
  const n = ++requestNumber;
  requestController?.abort();
  requestController = new AbortController();
  statusLine.classList.remove('error');
  statusLine.textContent = 'Обновляю отчёт…';
  report.setAttribute('aria-busy', 'true');
  try {
    for (const key of ['product', 'marketplace']) if (!params.get(key)) params.delete(key);
    const data = await json('/api/report?' + params, { signal: requestController.signal });
    if (n !== requestNumber) return;
    show(data);
    lastParams = new URLSearchParams(params);
    statusLine.textContent = prefix + 'Отчёт за ' + day(data.filters.start) + ' — ' + day(data.filters.end) + '.';
  } catch (error) {
    if (n !== requestNumber || error.name === 'AbortError') return;
    statusLine.classList.add('error');
    statusLine.textContent = prefix + (lastParams ? 'Показан предыдущий отчёт. ' : '') + error.message;
  } finally {
    if (n === requestNumber) report.removeAttribute('aria-busy');
  }
}

filters.addEventListener('submit', (event) => {
  event.preventDefault();
  void load();
});

function openEditor(next) {
  kind = next;
  const sale = kind === 'sale';
  movement.reset();
  movement.elements.date.value = lastParams?.get('end') || filters.elements.end.value;
  $('entry-product').value = filters.elements.product.value || $('entry-product').options[0]?.value || '';
  if (filters.elements.marketplace.value) movement.elements.marketplace.value = filters.elements.marketplace.value;
  $('editor-title').textContent = sale ? 'Новая продажа' : 'Новое поступление';
  $('editor-help').textContent = sale ? 'Расходы вводятся на всю продажу, а не на единицу товара.'
    : 'Вводите закупочную цену за единицу. Остатки и FIFO пересчитаются автоматически.';
  $('price-label').textContent = sale ? 'Цена продажи за единицу, ₽' : 'Цена закупки за единицу, ₽';
  for (const label of movement.querySelectorAll('.sale-only')) {
    label.hidden = !sale;
    label.querySelector('input,select').disabled = !sale;
  }
  $('entry-error').textContent = '';
  dialog.showModal();
}

for (const button of document.querySelectorAll('[data-open]')) {
  button.addEventListener('click', () => openEditor(button.dataset.open));
}
$('close').addEventListener('click', () => dialog.close());
dialog.addEventListener('cancel', (event) => { if (save.disabled) event.preventDefault(); });

function cents(value) {
  const [whole, fraction = ''] = (value || '0').split('.');
  const result = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
  if (!/^\d+(?:\.\d{1,2})?$/.test(value || '0') || !Number.isSafeInteger(result)) {
    throw new Error('Укажите сумму в рублях, не более двух знаков после точки.');
  }
  return result;
}

movement.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (save.disabled) return;
  save.disabled = true; $('close').disabled = true;
  $('entry-error').textContent = '';
  const form = Object.fromEntries(new FormData(movement));
  const data = { date: form.date, product: form.product, quantity: Number(form.quantity) };
  const sale = kind === 'sale';
  try {
    if (sale) Object.assign(data, { marketplace: form.marketplace,
      unit_price_cents: cents(form.price), commission_cents: cents(form.commission),
      logistics_cents: cents(form.logistics), ads_cents: cents(form.ads) });
    else data.unit_cost_cents = cents(form.price);
    const result = await json(sale ? '/api/sales' : '/api/receipts', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data)
    });
    dialog.close();
    const params = lastParams ? new URLSearchParams(lastParams) : new URLSearchParams(new FormData(filters));
    for (const key of ['start', 'end', 'product', 'marketplace']) {
      filters.elements[key].value = params.get(key) ?? '';
    }
    const outside = form.date < params.get('start') || form.date > params.get('end')
      || (params.has('product') && params.get('product') !== form.product)
      || (sale && params.has('marketplace') && params.get('marketplace') !== form.marketplace);
    const prefix = 'Операция №' + result.id + ' сохранена.' +
      (outside ? ' Запись вне выбранного среза. ' : ' ');
    await load(params, prefix);
  } catch (error) {
    $('entry-error').textContent = error.message;
  } finally {
    save.disabled = false; $('close').disabled = false;
  }
});

void load();
