import { useQuery } from '@tanstack/react-query';
import { Alert, Card, Col, Drawer, Empty, Row, Space, Spin, Tag, Typography } from 'antd';
import {
  CheckCircleOutlined,
  ClockCircleOutlined,
  CloseCircleOutlined,
  MinusCircleOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import { getQueryTurnTrace, type QueryTraceDto } from '../api/query';

const { Text } = Typography;

interface QueryTraceDrawerProps {
  open: boolean;
  turnId: string | null;
  cachedTrace?: QueryTraceDto | null;
  onClose: () => void;
}

const NODE_ORDER = [
  { key: 'intent', label: '意图识别' },
  { key: 'retrieval', label: '语义检索与表剪枝' },
  { key: 'plan', label: '查询规划' },
  { key: 'sql_guard', label: '安全规则校验' },
  { key: 'execution', label: '只读执行' },
  { key: 'attribution', label: '波动归因分析' },
  { key: 'synthesis', label: '结果整理与总结' },
];

const AGENT_LABELS: Record<string, string> = {
  QueryAgent: '智能问数',
  AnalysisAgent: '归因与深度分析',
};

const INTENT_TYPE_LABELS: Record<string, string> = {
  data_query: '数据查询',
  attribution: '波动归因',
  deep_analysis: '深度统计分析',
  clarification: '条件澄清',
  security_boundary: '安全拦截',
};

function renderNodeStatus(status: string | undefined) {
  switch (status) {
    case 'SUCCEEDED':
      return (
        <Tag color="success" icon={<CheckCircleOutlined />}>
          已完成
        </Tag>
      );
    case 'FAILED':
      return (
        <Tag color="error" icon={<CloseCircleOutlined />}>
          失败
        </Tag>
      );
    case 'RUNNING':
      return (
        <Tag color="processing" icon={<SyncOutlined spin />}>
          执行中
        </Tag>
      );
    default:
      return (
        <Tag color="default" icon={<MinusCircleOutlined />}>
          已跳过
        </Tag>
      );
  }
}

export function QueryTraceDrawer({ open, turnId, cachedTrace, onClose }: QueryTraceDrawerProps) {
  const traceQuery = useQuery({
    queryKey: ['query-trace', turnId],
    queryFn: () => getQueryTurnTrace(turnId!),
    enabled: open && Boolean(turnId),
    retry: false,
  });

  const trace = traceQuery.data || cachedTrace || null;
  const intentObj = (trace?.intent || {}) as Record<string, unknown>;
  const intentType = String(intentObj.intent_type || '');
  const tierUsage = (trace?.model_tier_usage || {}) as Record<string, Record<string, unknown>>;
  const evidence = (trace?.retrieved_evidence || {}) as Record<string, unknown>;

  const selectedTablesCount = Number(evidence.selected_tables_count ?? 0);
  const totalTables = Number(evidence.total_tables ?? 0);
  const compressionRatio =
    typeof evidence.schema_compression_ratio === 'number'
      ? `${Math.round(evidence.schema_compression_ratio * 100)}%`
      : null;
  const matchedMetricCount = Array.isArray(evidence.matched_metric_ids) ? evidence.matched_metric_ids.length : 0;
  const matchedTermCount = Array.isArray(evidence.matched_term_ids) ? evidence.matched_term_ids.length : 0;
  const matchedRuleCount = Array.isArray(evidence.matched_rule_ids) ? evidence.matched_rule_ids.length : 0;
  const matchedExampleCount = Array.isArray(evidence.few_shot_ids) ? evidence.few_shot_ids.length : 0;
  const embeddingDegraded = Boolean(evidence.embedding_degraded);
  const hasAnyEvidence =
    totalTables > 0 ||
    matchedMetricCount > 0 ||
    matchedTermCount > 0 ||
    matchedRuleCount > 0 ||
    matchedExampleCount > 0;

  return (
    <Drawer
      title="执行追踪"
      width={560}
      open={open}
      onClose={onClose}
    >
      {traceQuery.isLoading && !trace ? (
        <div style={{ textAlign: 'center', padding: 48 }}>
          <Spin tip="正在读取执行追踪明细..." />
        </div>
      ) : traceQuery.isError && !trace ? (
        <Alert type="warning" showIcon message="该轮次暂无可展示的追踪明细" />
      ) : !trace ? (
        <Empty description="暂无执行追踪记录" />
      ) : (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          {/* Overview Strip */}
          <Card size="small" styles={{ body: { padding: '12px 14px', background: '#F8FAFC' } }}>
            <Row gutter={[12, 8]}>
              <Col span={8}>
                <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
                  路由引擎
                </Text>
                <Text strong>{AGENT_LABELS[trace.routed_agent] || trace.routed_agent || '智能问数'}</Text>
              </Col>
              <Col span={8}>
                <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
                  识别意图
                </Text>
                <Text strong>{INTENT_TYPE_LABELS[intentType] || intentType || '常规分析'}</Text>
              </Col>
              <Col span={8}>
                <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
                  总耗时
                </Text>
                <Space size={4}>
                  <ClockCircleOutlined style={{ color: 'var(--dp-primary)', fontSize: 12 }} />
                  <Text strong>
                    {typeof trace.total_duration_ms === 'number' ? `${trace.total_duration_ms} ms` : '—'}
                  </Text>
                </Space>
              </Col>
            </Row>
          </Card>

          {/* 7-Node Execution Chain */}
          <Card size="small" title="链路节点状态">
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {NODE_ORDER.map((node, idx) => {
                const state = trace.node_statuses?.[node.key];
                return (
                  <div
                    key={node.key}
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      justifyContent: 'space-between',
                      gap: 12,
                      padding: '8px 10px',
                      borderRadius: 6,
                      border: '1px solid var(--dp-border)',
                      background: state?.status === 'FAILED' ? '#FEF2F2' : '#FFFFFF',
                    }}
                  >
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <Text strong style={{ fontSize: 13 }}>
                        {idx + 1}. {node.label}
                      </Text>
                      {state?.detail && (
                        <Text
                          type="secondary"
                          style={{ display: 'block', fontSize: 12, marginTop: 2 }}
                        >
                          {state.detail}
                        </Text>
                      )}
                    </div>
                    {renderNodeStatus(state?.status)}
                  </div>
                );
              })}
            </div>
          </Card>

          {/* Model Tier Usage */}
          <Card size="small" title="模型调度与消耗">
            <Row gutter={[12, 12]}>
              {[
                { key: 'fast', label: '轻量模型' },
                { key: 'strong', label: '主力模型' },
              ].map((tier) => {
                const info = tierUsage[tier.key] || {};
                const calls = Number(info.calls || 0);
                const promptTokens = Number(info.prompt_tokens || 0);
                const completionTokens = Number(info.completion_tokens || 0);
                const durationMs = Number(info.duration_ms || 0);
                return (
                  <Col span={12} key={tier.key}>
                    <div
                      style={{
                        border: '1px solid var(--dp-border)',
                        borderRadius: 8,
                        padding: '10px 12px',
                        background: '#F9FAFB',
                      }}
                    >
                      <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
                        {tier.label}
                      </Text>
                      <Text strong ellipsis style={{ display: 'block', margin: '2px 0 6px' }}>
                        {String(info.model || '规则引擎')}
                      </Text>
                      <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
                        调用 {calls} 次 · {durationMs} ms
                      </Text>
                      <Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
                        输入 {promptTokens} / 输出 {completionTokens}
                      </Text>
                    </div>
                  </Col>
                );
              })}
            </Row>
          </Card>

          {/* Retrieved Evidence */}
          <Card size="small" title="召回上下文依据">
            {!hasAnyEvidence ? (
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                本轮未命中额外语义规则或历史示例，已基于授权表结构执行。
              </Text>
            ) : (
              <Space direction="vertical" size={10} style={{ width: '100%' }}>
                <Space wrap size={[8, 8]}>
                  {totalTables > 0 && (
                    <Tag color="blue">
                      表范围：{selectedTablesCount} / {totalTables} 张
                      {compressionRatio ? `（剪枝率 ${compressionRatio}）` : ''}
                    </Tag>
                  )}
                  <Tag color={matchedMetricCount > 0 ? 'cyan' : 'default'}>
                    命中标准指标：{matchedMetricCount} 项
                  </Tag>
                  <Tag color={matchedTermCount > 0 ? 'blue' : 'default'}>
                    命中业务术语：{matchedTermCount} 项
                  </Tag>
                  <Tag color={matchedRuleCount > 0 ? 'orange' : 'default'}>
                    生效表级规则：{matchedRuleCount} 条
                  </Tag>
                  <Tag color={matchedExampleCount > 0 ? 'green' : 'default'}>
                    参考 SQL 示例：{matchedExampleCount} 条
                  </Tag>
                </Space>
                {embeddingDegraded && (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    注：当前检索已启用词法回退匹配。
                  </Text>
                )}
              </Space>
            )}
          </Card>
        </Space>
      )}
    </Drawer>
  );
}
