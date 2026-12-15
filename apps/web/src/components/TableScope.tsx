import { suggestTables } from './tableSuggestions';
import { useState } from 'react';
import { Button, Modal, Select, Space, Typography, message } from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { addMysqlTables, getDatasetDetail, listDatasourceTables, type DatasetDto } from '../api/datasets';
import { listRelations, updateRelation } from '../api/semantics';

type Props = {
  dataset: DatasetDto;
  selected?: string[];
  onChange?: (ids: string[]) => void;
  disabled?: boolean;
  label?: string;
  terms?: string[];
};

export function TableScope({ dataset, selected = [], onChange, disabled, label, terms }: Props) {
  const [open, setOpen] = useState(false);
  const [dropdown, setDropdown] = useState<'extra' | 'scope' | null>(null);
  const [adding, setAdding] = useState(false);
  const [extra, setExtra] = useState<string[]>([]);
  const [draft, setDraft] = useState<string[]>([]);
  const cache = useQueryClient();
  const id = dataset.id;
  const mysql = dataset.source_type === 'MYSQL' && !!dataset.datasource_id;
  const detail = useQuery({
    queryKey: ['dataset', id], queryFn: () => getDatasetDetail(id), enabled: open,
  });
  const tables = detail.data?.tables ?? [];
  const relations = useQuery({
    queryKey: ['semantics-relations', id], queryFn: () => listRelations(id),
    enabled: open && tables.length > 1,
  });
  const available = useQuery({
    queryKey: ['datasource-tables', dataset.datasource_id],
    queryFn: () => listDatasourceTables(dataset.datasource_id!),
    enabled: open && adding && mysql, retry: false, gcTime: 0,
  });
  const names = new Set(tables.map(t => t.physical_name));
  const candidates = available.data?.items ?? [];
  const options = suggestTables(candidates, names, terms ?? []);
  const suggestions = options.filter(o => o.route.length && (o.hits || o.distance === 1)).slice(0, 3);
  const fields = new Map(tables.flatMap(t => t.fields.map(f => [f.id, `${t.physical_name}.${f.physical_name}`] as const)));
  const links = (relations.data?.items ?? []).filter(r => r.status === 'ACTIVE' || (r.status === 'DRAFT' && r.source === 'PK_FK'));
  const refresh = async () => {
    await Promise.all(['datasets', 'dataset', 'semantics-relations', 'semantics-overview'].map(key =>
      cache.invalidateQueries({ queryKey: key === 'datasets' ? [key] : [key, id] })));
  };
  const add = useMutation({
    mutationFn: () => addMysqlTables(id, extra),
    onSuccess: async updated => {
      cache.setQueryData(['dataset', id], updated);
      if (draft.length && draft.length < 100) setDraft([...new Set([...draft, ...(updated.tables ?? [])
        .filter(t => extra.includes(t.physical_name)).map(t => t.id)])]);
      setExtra([]);
      setAdding(false);
      await refresh();
      message.success('已补充到当前数据集，请核对跨表关系');
    },
    onError: (e: Error) => message.error(e.message),
  });
  const enable = useMutation({
    mutationFn: (rid: string) => updateRelation(id, rid, { status: 'ACTIVE' }),
    onSuccess: async () => { await refresh(); message.success('已启用表关系'); },
    onError: (e: Error) => message.error(e.message),
  });
  const busy = add.isPending || enable.isPending;
  const close = () => { if (!busy) setOpen(false); };
  const invalid = draft.some(tid => !tables.some(t => t.id === tid)) || draft.length > 100;
  return <>
    <Button size={onChange ? 'small' : 'middle'} type={onChange ? 'text' : 'default'}
      disabled={disabled} onClick={() => {
        setDropdown(null); setDraft(selected); setExtra([]); setAdding(!onChange || (!!terms && !selected.length && mysql)); setOpen(true);
      }}>
      {label ?? (onChange ? selected.length ? `限定 ${selected.length} 张表` : '自动选表' : '补充表')}
    </Button>
    <Modal title={onChange ? '问数范围' : '补充数据表'} open={open} onCancel={close}
      footer={<Space>
        {onChange && <Button disabled={busy} onClick={close}>取消</Button>}
        <Button type="primary" disabled={busy || !!extra.length || (onChange && invalid) || detail.isLoading}
          onClick={() => { onChange?.(draft); close(); }}>{onChange ? '应用范围' : '完成'}</Button>
      </Space>}>
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        {detail.isError && <Typography.Text type="danger">读取数据集失败，请重新打开。</Typography.Text>}
        {onChange && <>
          <Typography.Text type="secondary">默认按问题自动选表。限定后，本会话接下来的问题只使用所选表，请包含必要的中间表。</Typography.Text>
          <Select mode="multiple" allowClear maxCount={100} style={{ width: '100%' }}
            aria-label="限定问数表" placeholder="自动选表" value={draft} disabled={busy}
            open={dropdown === 'scope'} onDropdownVisibleChange={visible => setDropdown(visible ? 'scope' : null)}
            onSelect={() => setDropdown(null)} loading={detail.isLoading} onChange={setDraft} optionFilterProp="label"
            options={tables.map(t => ({ value: t.id, label: [t.display_name,
              t.display_name !== t.physical_name && t.physical_name, t.comment].filter(Boolean).join(' · ') }))} />
          {!!draft.length && <Button type="link" size="small" disabled={busy} onClick={() => setDraft([])}>恢复自动选表</Button>}
        </>}
        {mysql && (!adding
          ? <Button disabled={busy} onClick={() => setAdding(true)}>从当前连接补充表</Button>
          : <Space direction="vertical" style={{ width: '100%' }}>
              <Typography.Text>补充到「{dataset.name}」后，所有使用此数据集的会话均可使用。</Typography.Text>
              {terms && suggestions.map(o => (
                <div key={o.value} style={{ display: 'flex', gap: 8, alignItems: 'center', justifyContent: 'space-between' }}>
                  <Typography.Text style={{ fontSize: 13, overflowWrap: 'anywhere' }}>
                    {o.hits ? '问题相关' : '外键关联'} · {o.route.join(' → ')}
                  </Typography.Text>
                  <Button size="small" disabled={busy || o.route.slice(1).every(n => extra.includes(n))
                    || new Set([...extra, ...o.route.slice(1)]).size + draft.length > 100}
                    onClick={() => setExtra([...new Set([...extra, ...o.route.slice(1)])])}>
                    {o.distance > 1 ? '选中整条路径' : '选中'}
                  </Button>
                </div>
              ))}
              <Select mode="multiple" optionFilterProp="label" aria-label="补充数据表" style={{ width: '100%' }}
                placeholder="搜索同一数据库中的表或视图" value={extra} options={options}
                disabled={busy || !detail.data} maxCount={Math.max(1, 100 - draft.length)}
                open={dropdown === 'extra'} onDropdownVisibleChange={visible => setDropdown(visible ? 'extra' : null)}
                onSelect={() => setDropdown(null)} loading={available.isFetching} onChange={setExtra} notFoundContent="没有可补充的表" />
              {available.isError && <Button type="link" onClick={() => void available.refetch()}>读取失败，重新加载</Button>}
              <Button disabled={!extra.length || busy} loading={add.isPending} onClick={() => add.mutate()}>确认补充</Button>
            </Space>)}
        {tables.length > 1 && <Space direction="vertical" style={{ width: '100%' }}>
          <Space><Typography.Text strong>表关系</Typography.Text>
            <Link target="_blank" rel="noopener" to={`/semantics?datasetId=${id}&tab=relations`}>配置关系</Link>
          </Space>
          {relations.isError ? '读取表关系失败，请重新打开。' : !relations.isLoading && !links.length &&
            '尚无可用关系。需要联合分析时，请先配置并启用关联字段。'}
          <div style={{ maxHeight: 240, overflow: 'auto' }}>
            {links.map(r => <div key={r.id} style={{ display: 'flex', gap: 12, justifyContent: 'space-between',
              padding: '10px 0', borderTop: '1px solid #E2E8F0', fontSize: 13 }}>
              <span style={{ overflowWrap: 'anywhere' }}>{r.join_keys.map(k =>
                `${fields.get(k.left_field_id) ?? '字段不可用'} = ${fields.get(k.right_field_id) ?? '字段不可用'}`
              ).join(' 且 ')} · {({'N:1':'多对一','1:N':'一对多','1:1':'一对一','N:M':'多对多'})[r.cardinality]}</span>
              {r.status === 'ACTIVE' ? <span style={{ whiteSpace: 'nowrap', color: '#4B5563' }}>已启用</span> :
                <Button size="small" disabled={busy || !r.join_keys.length || r.join_keys.some(k =>
                  !fields.has(k.left_field_id) || !fields.has(k.right_field_id))}
                  onClick={() => enable.mutate(r.id)}>确认启用</Button>}
            </div>)}
          </div>
        </Space>}
      </Space>
    </Modal>
  </>;
}
