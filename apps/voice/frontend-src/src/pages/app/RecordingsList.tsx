import { Fragment, useLayoutEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { fetchRecordings } from '@/api/endpoints';
import { Button } from '@/components/Button';
import { Status } from '@/components/Status';
import { Avatar } from '@/components/Avatar';
import { Icon } from '@/components/Icon';
import { EmptyState } from '@/components/EmptyState';
import { PageLoading } from '@/components/PageLoading';
import { Diag } from '@/components/Diag';
import { useAuth } from '@/context/auth';
import { readApiError } from '@/api/client';
import { recordingState, recordingStatus } from '@/utils/recording';
import type { Recording } from '@/api/types';

const MEETING_TYPES = ['全部', '内部会议', '客户调研', '方案汇报', '销售电话'];
const STATES = ['all', 'active', 'failed', 'done', 'pending'];
// 打开详情前的位置。下一次进入列表时，条件相同就恢复
type Opened = { url: string; id: string; top: number } | null;
let opened: Opened = null;
function setOpened(value: Opened) { opened = value; }

export function RecordingsList() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const latestParams = useRef(params);
  useLayoutEffect(() => { latestParams.current = params; }, [params]);
  const navigate = useNavigate();
  const canSeeTeam = user?.role === 'manager';
  const isOrgWide = canSeeTeam && (user?.managed_team_ids ?? []).includes('*');
  const scope = canSeeTeam && (params.get('scope') === 'team' || (!params.has('scope') && isOrgWide)) ? 'team' : 'mine';
  const q = params.get('q') ?? '';
  // 地址更新是异步的，输入框直接绑定地址会丢字、打断拼音，所以自己持有文字；地址由别处改变时再对齐
  const location = useLocation();
  const [text, setText] = useState(q);
  const [syncedKey, setSyncedKey] = useState(location.key);
  if (syncedKey !== location.key) {
    setSyncedKey(location.key);
    if (!location.state?.typing) setText(q);
  }
  const meetingType = MEETING_TYPES.includes(params.get('type') ?? '') ? params.get('type')! : '全部';
  const state = STATES.includes(params.get('status') ?? '') ? params.get('status')! : 'all';
  function filter(key: string, value: string) {
    const next = new URLSearchParams(latestParams.current);
    if (!value || value === '全部' || value === 'all') next.delete(key);
    else next.set(key, value);
    latestParams.current = next;
    setParams(next, { replace: true, state: { typing: key === 'q' } });
  }
  function clearFilters() {
    const next = new URLSearchParams({ scope });
    latestParams.current = next;
    setParams(next, { replace: true });
  }
  const query = useQuery({
    queryKey: ['recordings', scope, meetingType, q],
    queryFn: () => fetchRecordings({ scope, meeting_type: meetingType, q }),
    refetchInterval: 6000,
  });
  const filtered = (query.data ?? []).filter(rec => state === 'all' || recordingState(rec) === state);
  const groups = new Map<string, Recording[]>();
  for (const rec of filtered) {
    const day = rec.updated_at?.slice(0, 10) || '日期未记录';
    groups.set(day, [...(groups.get(day) ?? []), rec]);
  }
  const hasFilters = !!q || meetingType !== '全部' || state !== 'all';
  const backTo = '/app/recordings' + (params.size ? '?' + params : '');
  const tableRef = useRef<HTMLTableElement>(null);
  const remember = (id: string) => setOpened({ url: backTo, id, top: document.getElementById('main')?.scrollTop ?? 0 });
  const restoreRef = useRef(opened);
  useLayoutEffect(() => setOpened(null), []);
  useLayoutEffect(() => {
    if (!tableRef.current || restoreRef.current?.url !== backTo) return;
    const { id, top } = restoreRef.current;
    restoreRef.current = null;
    document.getElementById('main')?.scrollTo(0, top);
    const link = tableRef.current.querySelector<HTMLElement>('a[href$="/' + CSS.escape(id) + '"]');
    link?.focus({ preventScroll: true });
    link?.scrollIntoView({ block: 'nearest' });
  }, [backTo, filtered.length]);
  return (
    <div className="recordings-page">
      <h1 className="sr-only">录音库</h1>
      <div className="recordings-toolbar">
        {canSeeTeam && <div className="filter-bar__segments" role="group" aria-label="可见范围">
          <button aria-pressed={scope === 'mine'} onClick={() => filter('scope', 'mine')}>我的录音</button>
          <button aria-pressed={scope === 'team'} onClick={() => filter('scope', 'team')}>{isOrgWide ? '全部录音' : '团队录音'}</button>
        </div>}
        <label className="recordings-search">
          <Icon name="search" size={14} />
          <input type="search" aria-label="搜索录音" placeholder="搜索标题、客户、标签、负责人" value={text} onChange={e => { setText(e.target.value); if (!(e.nativeEvent as InputEvent).isComposing) filter('q', e.target.value); }} onCompositionEnd={e => filter('q', e.currentTarget.value)} />
        </label>
        <Button variant="primary" onClick={() => navigate('/app/recordings/new')}>上传录音</Button>
      </div>
      <div className="recordings-filters">
        <span className="recordings-count" role="status">{query.data ? filtered.length + ' 条录音' : query.isLoading ? '加载中' : '加载失败'}</span>
        <select value={state} onChange={e => filter('status', e.target.value)} aria-label="处理状态">
          <option value="all">全部状态</option><option value="active">处理中</option><option value="failed">处理失败</option><option value="done">已生成</option><option value="pending">未完成</option>
        </select>
        <select value={meetingType} onChange={e => filter('type', e.target.value)} aria-label="会议类型">
          {MEETING_TYPES.map(t => <option key={t} value={t}>{t === '全部' ? '全部类型' : t}</option>)}
        </select>
        {hasFilters && <Button size="sm" onClick={clearFilters}>清除筛选</Button>}
      </div>
      {query.isError && <Diag code="REC_E_LIST">{query.data && '刷新失败，显示的是上次结果。'}{readApiError(query.error)}<Button onClick={() => query.refetch()}>重试</Button></Diag>}
      {query.isLoading ? <PageLoading /> : !query.data ? null : filtered.length === 0 ? (
        <EmptyState description={hasFilters ? '当前条件没有匹配的录音。' : '还没有录音，上传一段开始。'} action={<Button onClick={() => hasFilters ? clearFilters() : navigate('/app/recordings/new')}>{hasFilters ? '清除筛选' : '上传录音'}</Button>} />
      ) : <table ref={tableRef} className="recordings-table" aria-label="录音库">
        <colgroup><col /><col className="recordings-state" /><col className="recordings-type" /><col className="recordings-tag" /><col className="recordings-duration" /><col className="recordings-date" /><col className="recordings-owner" /></colgroup>
        <thead className="sr-only"><tr><th>录音</th><th>状态</th><th>会议类型</th><th>客户 / 项目</th><th>时长</th><th>更新时间</th><th>负责人</th></tr></thead>
        <tbody>{[...groups.entries()].sort(([a], [b]) => b.localeCompare(a)).map(([day, rows]) => <Fragment key={day}>
          <tr className="recordings-group"><th colSpan={7} scope="rowgroup">{day}<span>{rows.length}</span></th></tr>
          {rows.map(rec => {
            const status = recordingStatus(rec);
            const to = '/app/recordings/' + rec.id;
            return <tr key={rec.id} className="recordings-row" onClick={e => { remember(rec.id); if (!(e.target as HTMLElement).closest('a')) navigate(to, { state: { backTo } }); }}>
              <td className="recordings-name"><Link to={to} state={{ backTo }} title={rec.title}>{rec.title}</Link></td>
              <td className="recordings-state"><Status tone={status.tone}>{status.label}</Status></td>
              <td className="recordings-type"><span className="recording-tag">{rec.meeting_type}</span></td>
              <td className="recordings-tag" title={rec.tag ?? undefined}>{rec.tag}</td>
              <td className="recordings-duration tnum">{rec.duration_label}</td>
              <td className="recordings-date" title={rec.updated_at}>{rec.updated_at?.slice(11, 16)}</td>
              <td className="recordings-owner"><span title={rec.owner_name} aria-label={'负责人：' + rec.owner_name}><Avatar name={rec.owner_name} size="sm" /></span></td>
            </tr>;
          })}
        </Fragment>)}</tbody>
      </table>}
    </div>
  );
}
