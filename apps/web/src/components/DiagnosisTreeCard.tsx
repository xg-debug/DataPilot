import React, { useState } from 'react';
import { Button, Space, Typography } from 'antd';
import { CaretDownOutlined, CaretRightOutlined, CodeOutlined } from '@ant-design/icons';
import type { DiagnosisNode, DiagnosisTreePayload } from '../api/query';

const { Text } = Typography;

function formatNum(val: number): string {
  if (!Number.isFinite(val)) return '—';
  const absVal = Math.abs(val);
  if (absVal > 0 && absVal < 1) {
    return val.toFixed(4).replace(/\.?0+$/, '');
  }
  if (Number.isInteger(val)) {
    return val.toLocaleString('zh-CN');
  }
  return val.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
}

function formatSignedDelta(val: number): string {
  const formatted = formatNum(val);
  return val > 0 ? `+${formatted}` : formatted;
}

const NODE_TYPE_LABEL: Record<DiagnosisNode['node_type'], string> = {
  metric: '总指标',
  factor: '构成因子',
  dimension_slice: '维度切片',
};

interface DiagnosisNodeRowProps {
  node: DiagnosisNode;
  depth: number;
}

const DiagnosisNodeRow: React.FC<DiagnosisNodeRowProps> = ({ node, depth }) => {
  const [expanded, setExpanded] = useState(depth < 2);
  const [showSql, setShowSql] = useState(false);

  const hasChildren = Array.isArray(node.children) && node.children.length > 0;
  const contribAbs = Math.min(100, Math.max(0, Math.abs(node.contribution_pct || 0)));
  const isNegative = node.delta < 0;
  const isPositive = node.delta > 0;
  const deltaColor = isNegative ? '#DC2626' : isPositive ? '#16A34A' : '#4B5563';

  return (
    <div style={{ marginLeft: depth > 0 ? 18 : 0, marginTop: depth > 0 ? 8 : 0 }}>
      <div
        style={{
          background: node.is_primary_driver ? '#F8FAFC' : '#FFFFFF',
          border: node.is_primary_driver ? '1px solid #93C5FD' : '1px solid #E5E7EB',
          borderRadius: 6,
          padding: '10px 12px',
        }}
      >
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 8,
          }}
        >
          <Space size={6} wrap>
            {hasChildren ? (
              <Button
                type="text"
                size="small"
                style={{ padding: '0 4px', height: 22, color: '#4B5563' }}
                icon={expanded ? <CaretDownOutlined /> : <CaretRightOutlined />}
                onClick={() => setExpanded((prev) => !prev)}
                aria-label={expanded ? '收起子节点' : '展开子节点'}
              />
            ) : (
              <span style={{ display: 'inline-block', width: 22 }} />
            )}
            <Text strong style={{ color: '#111827', fontSize: 13 }}>
              {node.label}
            </Text>
            <span
              style={{
                fontSize: 11,
                color: '#4B5563',
                background: '#F3F4F6',
                border: '1px solid #E5E7EB',
                borderRadius: 4,
                padding: '1px 6px',
              }}
            >
              {NODE_TYPE_LABEL[node.node_type] ?? '分析节点'}
            </span>
            {node.node_type !== 'metric' && node.is_primary_driver && node.contribution_pct > 0 && (
              <span
                style={{
                  fontSize: 11,
                  fontWeight: 500,
                  color: '#1D4ED8',
                  background: '#EFF6FF',
                  border: '1px solid #BFDBFE',
                  borderRadius: 4,
                  padding: '1px 6px',
                }}
              >
                主要贡献项
              </span>
            )}
          </Space>

          <Space size={16} wrap style={{ fontSize: 12 }}>
            <span style={{ color: '#4B5563' }}>
              {formatNum(node.base_value)} → <strong style={{ color: '#111827' }}>{formatNum(node.curr_value)}</strong>
            </span>
            <span style={{ color: deltaColor, fontWeight: 600 }}>
              {formatSignedDelta(node.delta)}
              {typeof node.delta_pct === 'number'
                ? ` (${node.delta_pct > 0 ? '+' : ''}${node.delta_pct.toFixed(1)}%)`
                : ''}
            </span>
            {node.node_type !== 'metric' && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 132 }}>
                <div
                  style={{
                    width: 64,
                    height: 6,
                    background: '#E5E7EB',
                    borderRadius: 3,
                    overflow: 'hidden',
                  }}
                >
                  <div
                    style={{
                      width: `${contribAbs}%`,
                      height: '100%',
                      background: node.contribution_pct < 0 ? '#B45309' : node.is_primary_driver ? '#2563EB' : '#64748B',
                    }}
                  />
                </div>
                <Text style={{ fontSize: 12, color: '#4B5563' }}>
                  {node.contribution_pct < 0 ? '抵消' : '贡献'} {Math.abs(node.contribution_pct || 0).toFixed(1)}%
                </Text>
              </div>
            )}
            {node.sql_redacted && (
              <Button
                type="text"
                size="small"
                icon={<CodeOutlined />}
                style={{ color: '#4B5563', fontSize: 12, padding: '0 6px', height: 22 }}
                onClick={() => setShowSql((prev) => !prev)}
              >
                {showSql ? '收起口径 SQL' : '查看口径 SQL'}
              </Button>
            )}
          </Space>
        </div>

        {showSql && node.sql_redacted && (
          <pre
            style={{
              margin: '8px 0 0 28px',
              padding: '8px 10px',
              background: '#F8FAFC',
              border: '1px solid #E5E7EB',
              borderRadius: 4,
              fontSize: 12,
              color: '#1F2937',
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-all',
            }}
          >
            {node.sql_redacted}
          </pre>
        )}
      </div>

      {hasChildren && expanded && (
        <div style={{ borderLeft: '1px solid #E5E7EB', paddingLeft: 10, marginLeft: 10 }}>
          {node.children.map((child) => (
            <DiagnosisNodeRow key={child.node_id} node={child} depth={depth + 1} />
          ))}
        </div>
      )}
    </div>
  );
};

interface DiagnosisTreeCardProps {
  tree: DiagnosisTreePayload;
}

export const DiagnosisTreeCard: React.FC<DiagnosisTreeCardProps> = ({ tree }) => {
  return (
    <div
      style={{
        background: '#FFFFFF',
        border: '1px solid #E5E7EB',
        borderRadius: 8,
        padding: 16,
        marginBottom: 12,
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 8,
          marginBottom: 10,
          paddingBottom: 10,
          borderBottom: '1px solid #E5E7EB',
        }}
      >
        <Space size={8} wrap>
          <span
            style={{
              display: 'inline-block',
              width: 3,
              height: 14,
              background: '#2563EB',
              borderRadius: 2,
            }}
          />
          <Text strong style={{ fontSize: 14, color: '#111827' }}>
            {tree.metric_name} 波动归因拆解
          </Text>
          <span
            style={{
              fontSize: 12,
              color: '#4B5563',
              background: '#F8FAFC',
              border: '1px solid #E5E7EB',
              borderRadius: 4,
              padding: '1px 8px',
            }}
          >
            基期 {tree.base_period} → 本期 {tree.curr_period}
          </span>
        </Space>
        <Text style={{ fontSize: 12, color: '#6B7280' }}>
          各层占比按对应指标的净变化计算
        </Text>
      </div>

      {tree.summary && (
        <div
          style={{
            background: '#F8FAFC',
            border: '1px solid #E5E7EB',
            borderRadius: 6,
            padding: '8px 12px',
            marginBottom: 12,
            fontSize: 13,
            color: '#111827',
          }}
        >
          {tree.summary}
        </div>
      )}

      <DiagnosisNodeRow node={tree.root} depth={0} />
    </div>
  );
};
