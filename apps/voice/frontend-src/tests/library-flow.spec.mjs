// 录音检索到详情：长标题、加载、无结果、返回定位、失败恢复。只用合成数据，不连后端。
import { test, expect } from '@playwright/test';
import { setup } from './fixtures.mjs';

const LONG = '示例精工制造有限公司二期产线改造项目第三轮需求调研与现场走访记录（含设备点检、来料检验、工单派发、库存盘点、质量追溯与报表口径确认）会议录音整理稿最终确认版';
const CODE = 'PRJ-2026-1228-NEEDS-REVIEW-ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789-REV-000000000042';
const rows = page => page.locator('.recordings-row');
const main = page => page.locator('#main');
const scrollTop = page => main(page).evaluate(el => el.scrollTop);
const fits = locator => locator.evaluate(el => el.scrollWidth <= el.clientWidth + 1);

// 按住接口不返回，直到调用 release
async function hold(page, pattern) {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route(pattern, async route => { await gate; await route.fallback(); });
  return release;
}

for (const width of [1440, 1024, 390]) test('长标题和长编码完整可达 ' + width, async ({ page }) => {
  const f = await setup(page);
  Object.assign(f.recordings[0], { title: LONG, tag: LONG, filename: CODE + '.wav' });
  f.recordings[4].title = CODE;
  await page.setViewportSize({ width, height: 900 });
  await page.goto('/app/recordings');
  await expect(rows(page)).toHaveCount(18);
  expect(await fits(page.locator('.recordings-page'))).toBe(true);
  for (const title of [LONG, CODE]) {
    const link = page.getByRole('link', { name: title, exact: true });
    // 单行截断时悬停能看全文，手机上直接换行
    await expect(link).toHaveAttribute('title', title);
    if (width === 390) expect(await fits(link)).toBe(true);
    await link.click();
    const heading = page.getByRole('heading', { name: title, exact: true });
    await expect(heading).toBeInViewport({ ratio: 1 });
    expect(await fits(heading)).toBe(true);
    expect(await fits(page.locator('.record-page'))).toBe(true);
    await page.getByRole('link', { name: '返回录音库', exact: true }).click();
  }
  expect(f.unexpected).toEqual([]); expect(f.errors).toEqual([]);
});

test('列表和详情加载时有提示，不误报空列表', async ({ page }) => {
  const f = await setup(page);
  const releaseList = await hold(page, url => url.pathname === '/api/recordings');
  await page.goto('/app/recordings');
  await expect(page.getByRole('status')).toHaveText('加载中');
  await expect(page.locator('.page-loading')).toHaveAttribute('aria-busy', 'true');
  await expect(page.locator('.empty-state')).toHaveCount(0);
  await expect(page.getByLabel('搜索录音', { exact: true })).toBeEditable();
  releaseList();
  await expect(rows(page)).toHaveCount(18);
  await expect(page.getByRole('status')).toHaveText('18 条录音');
  const releaseDetail = await hold(page, url => url.pathname === '/api/recordings/rec-0');
  await rows(page).first().getByRole('link').click();
  await expect(page.locator('.page-loading')).toHaveAttribute('aria-busy', 'true');
  releaseDetail();
  await expect(page.getByRole('heading', { name: '远川制造 · 需求调研', exact: true })).toBeVisible();
  expect(f.errors).toEqual([]);
});

test('无结果给出清除筛选，没有录音时给出上传入口', async ({ page }) => {
  const f = await setup(page);
  await page.goto('/app/recordings?q=' + encodeURIComponent('不存在的会议') + '&type=' + encodeURIComponent('客户调研') + '&status=done');
  await expect(page.getByText('当前条件没有匹配的录音。')).toBeVisible();
  await expect(page.getByLabel('搜索录音', { exact: true })).toHaveValue('不存在的会议');
  await page.locator('.empty-state').getByRole('button', { name: '清除筛选', exact: true }).click();
  await expect(rows(page)).toHaveCount(18);
  await expect(page.getByLabel('搜索录音', { exact: true })).toHaveValue('');
  await expect(page.getByLabel('会议类型', { exact: true })).toHaveValue('全部');
  await expect(page.getByLabel('处理状态', { exact: true })).toHaveValue('all');
  f.recordings.length = 0;
  await page.reload();
  await expect(page.getByText('还没有录音，上传一段开始。')).toBeVisible();
  await page.locator('.empty-state').getByRole('button', { name: '上传录音', exact: true }).click();
  await expect(page).toHaveURL(/\/app\/recordings\/new$/);
  expect(f.unexpected).toEqual([]); expect(f.errors).toEqual([]);
});

test('连续输入和在中间插入都不丢字', async ({ page }) => {
  const f = await setup(page);
  await page.goto('/app/recordings');
  const search = page.getByLabel('搜索录音', { exact: true });
  await search.pressSequentially('项目会议 1');
  await expect(search).toHaveValue('项目会议 1');
  for (let i = 0; i < 4; i++) await search.press('ArrowLeft');
  await search.pressSequentially('ABC');
  await expect(search).toHaveValue('项目ABC会议 1');
  await expect(page).toHaveURL(url => url.searchParams.get('q') === '项目ABC会议 1');
  // 地址由别处改变时，输入框跟着变
  await page.getByRole('navigation', { name: '主导航' }).getByRole('link', { name: '录音库', exact: true }).click();
  await expect(search).toHaveValue('');
  await expect(rows(page)).toHaveCount(18);
  expect(f.errors).toEqual([]);
});

test('拼音上屏后才检索，中途不打断', async ({ page }) => {
  const f = await setup(page);
  await page.goto('/app/recordings');
  await expect(rows(page)).toHaveCount(18);
  const search = page.getByLabel('搜索录音', { exact: true });
  await search.focus();
  const ime = await page.context().newCDPSession(page);
  for (const text of ['y', 'yu', 'yuan', "yuan'chuan"]) {
    await ime.send('Input.imeSetComposition', { text, selectionStart: text.length, selectionEnd: text.length });
    await expect(search).toHaveValue(text);
  }
  await expect(rows(page)).toHaveCount(18);
  await ime.send('Input.insertText', { text: '远川' });
  await expect(search).toHaveValue('远川');
  await expect(rows(page)).toHaveCount(1);
  expect(f.requests.filter(r => r.path === '/api/recordings' && r.search.includes('yuan'))).toHaveLength(0);
  expect(f.errors).toEqual([]);
});

for (const back of ['link', 'history']) for (const width of [1440, 390]) {
  test(`从详情返回保持条件、滚动位置和所在行 ${back} ${width}`, async ({ page }) => {
    const f = await setup(page);
    await page.setViewportSize({ width, height: 520 });
    const query = '?q=' + encodeURIComponent('项目') + '&scope=team';
    await page.goto('/app/recordings' + query);
    await expect(rows(page)).toHaveCount(17);
    const link = page.getByRole('link', { name: '项目会议 14', exact: true });
    // 第二轮详情已有缓存，打开时不经过加载态
    for (let round = 0; round < 2; round++) {
      await link.scrollIntoViewIfNeeded();
      const before = await scrollTop(page);
      expect(before).toBeGreaterThan(100);
      await link.click();
      const heading = page.getByRole('heading', { name: '项目会议 14', exact: true });
      await expect(heading).toBeInViewport({ ratio: 1 });
      expect(await scrollTop(page)).toBe(0);
      if (back === 'link') await page.getByRole('link', { name: '返回录音库', exact: true }).click();
      else await page.goBack();
      await expect(rows(page)).toHaveCount(17);
      expect(new URL(page.url()).search).toBe(new URL('http://x/' + query).search);
      await expect(page.getByLabel('搜索录音', { exact: true })).toHaveValue('项目');
      await expect.poll(() => scrollTop(page)).toBe(before);
      await expect(link).toBeFocused();
      await expect(link).toBeInViewport({ ratio: 1 });
    }
    // 从详情去另一个条件的列表，从头看，不沿用旧位置
    await link.click();
    await page.getByRole('navigation', { name: '位置' }).getByRole('link', { name: '录音库', exact: true }).click();
    await expect(rows(page)).toHaveCount(18);
    await expect(page.getByLabel('搜索录音', { exact: true })).toHaveValue('');
    expect(await scrollTop(page)).toBe(0);
    expect(f.unexpected).toEqual([]); expect(f.errors).toEqual([]);
  });
}

test('首次加载失败说明原因，重试后保留条件', async ({ page }) => {
  const f = await setup(page, { apiError: '/api/recordings' });
  await page.goto('/app/recordings?q=' + encodeURIComponent('远川'));
  await expect(page.getByText('测试请求失败，重试后继续。')).toBeVisible();
  await expect(page.locator('.empty-state')).toHaveCount(0);
  await expect(page.getByRole('status')).toHaveText('加载失败');
  f.state.apiError = '';
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await expect(rows(page)).toHaveCount(1);
  await expect(page.getByLabel('搜索录音', { exact: true })).toHaveValue('远川');
  f.state.apiError = '/api/recordings/rec-0';
  await rows(page).getByRole('link').click();
  await expect(page.getByText('测试请求失败，重试后继续。')).toBeVisible();
  f.state.apiError = '';
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await expect(page.getByRole('heading', { name: '远川制造 · 需求调研', exact: true })).toBeVisible();
  await page.getByRole('link', { name: '返回录音库', exact: true }).click();
  await expect(page.getByLabel('搜索录音', { exact: true })).toHaveValue('远川');
  expect(f.errors).toEqual([]);
});

test('自动刷新失败时保留已加载的列表，恢复后提示消失', async ({ page }) => {
  const f = await setup(page);
  await page.clock.install();
  await page.goto('/app/recordings');
  await expect(rows(page)).toHaveCount(18);
  f.state.apiError = '/api/recordings';
  await page.clock.runFor(8000);
  await expect(page.getByText('测试请求失败，重试后继续。')).toBeVisible();
  await expect(rows(page)).toHaveCount(18);
  f.state.apiError = '';
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await expect(page.getByText('测试请求失败，重试后继续。')).toHaveCount(0);
  await expect(rows(page)).toHaveCount(18);
  expect(f.errors).toEqual([]);
});

test('详情自动刷新失败时不丢正在写的修改要求', async ({ page }) => {
  const f = await setup(page);
  await page.clock.install();
  await page.goto('/app/recordings/rec-0');
  await page.locator('.record-revise > summary').click();
  await page.getByLabel('纪要修改要求').fill('按议题整理，补充负责人');
  f.state.apiError = '/api/recordings/rec-0';
  await page.clock.runFor(8000);
  await expect(page.getByText('测试请求失败，重试后继续。')).toBeVisible();
  await expect(page.getByLabel('纪要修改要求')).toHaveValue('按议题整理，补充负责人');
  await expect(page.getByText('确认试用范围，保留原有数据与权限。')).toBeVisible();
  f.state.apiError = '';
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await expect(page.getByText('测试请求失败，重试后继续。')).toHaveCount(0);
  await expect(page.getByLabel('纪要修改要求')).toHaveValue('按议题整理，补充负责人');
  expect(f.errors).toEqual([]);
});
