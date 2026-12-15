import { useEffect, useRef } from 'react';
import * as echarts from 'echarts';
import { Empty } from 'antd';

export type ChartKind = 'bar' | 'line' | 'pie';

export interface ChartColumn {
  key: string;
  title: string;
  type: string;
}

interface EChartViewProps {
  columns: ChartColumn[];
  rows: Array<Record<string, unknown>>;
  chartKind: ChartKind;
  height?: number;
}

const NUMERIC_TYPE_SET = new Set([
  'number',
  'int',
  'integer',
  'bigint',
  'smallint',
  'float',
  'double',
  'numeric',
  'decimal',
]);

function isNumericColumn(col: ChartColumn, rows: Array<Record<string, unknown>>): boolean {
  const norm = (col.type || '').toLowerCase();
  if (norm === 'date' || norm === 'dimension') return false;
  if (NUMERIC_TYPE_SET.has(norm)) return true;
  if (norm.includes('int') || norm.includes('decimal') || norm.includes('float') || norm.includes('num')) {
    return true;
  }
  const sample = rows.find((r) => r[col.key] !== null && r[col.key] !== undefined);
  return sample !== undefined && typeof sample[col.key] === 'number';
}

export function normalizeChartColumns(
  schema: Array<{ name: string; label?: string; type?: string }> | undefined
): ChartColumn[] {
  if (!schema) return [];
  return schema.map((col) => ({
    key: col.name,
    title: col.label || col.name,
    type: col.type || 'text',
  }));
}

export function EChartView({ columns, rows, chartKind, height = 270 }: EChartViewProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const instanceRef = useRef<echarts.ECharts | null>(null);

  const hasRenderableData = columns.length > 0 && rows.length > 0;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = echarts.init(el);
    instanceRef.current = chart;

    const ro = new ResizeObserver(() => {
      chart.resize();
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      chart.dispose();
      instanceRef.current = null;
    };
  }, [hasRenderableData]);

  useEffect(() => {
    const chart = instanceRef.current;
    if (!chart || !hasRenderableData) return;

    const countGroups = columns.length === 2 && columns[1].key === 'record_count';
    const numCols = countGroups ? columns.slice(1) : columns.filter((c) => isNumericColumn(c, rows));
    const dimCol =
      columns.find((c) => !isNumericColumn(c, rows)) || columns[0];
    const effectiveNumCols = numCols.length > 0 ? numCols : columns.slice(1, 2);
    const primaryNum = effectiveNumCols[0];

    if (!dimCol || !primaryNum) {
      chart.clear();
      return;
    }

    const xData = rows.map((r) => String(r[dimCol.key] ?? ''));

    if (chartKind === 'pie') {
      chart.setOption(
        {
          tooltip: { trigger: 'item' },
          legend: { bottom: 0, type: 'scroll' },
          series: [
            {
              name: primaryNum.title,
              type: 'pie',
              radius: ['42%', '70%'],
              center: ['50%', '45%'],
              itemStyle: { borderRadius: 6, borderColor: '#fff', borderWidth: 2 },
              data: rows.map((r) => ({
                name: String(r[dimCol.key] ?? ''),
                value: Number(r[primaryNum.key] ?? 0),
              })),
            },
          ],
        },
        true
      );
      return;
    }

    const seriesType = chartKind === 'line' ? 'line' : 'bar';
    const colors = ['#2563EB', '#10B981', '#F59E0B', '#0EA5E9'];

    chart.setOption(
      {
        color: colors,
        tooltip: { trigger: 'axis' },
        legend: { top: 0 },
        grid: { left: 48, right: 24, top: 36, bottom: 28, containLabel: true },
        xAxis: {
          type: 'category',
          data: xData,
          axisLine: { lineStyle: { color: '#CBD5E1' } },
          axisLabel: { color: '#475569' },
        },
        yAxis:
          effectiveNumCols.length > 1
            ? [
                {
                  type: 'value',
                  name: effectiveNumCols[0].title,
                  splitLine: { lineStyle: { color: '#F1F5F9' } },
                },
                {
                  type: 'value',
                  name: effectiveNumCols[1].title,
                  splitLine: { show: false },
                },
              ]
            : [{ type: 'value', splitLine: { lineStyle: { color: '#F1F5F9' } } }],
        series: effectiveNumCols.map((col, idx) => ({
          name: col.title,
          type: seriesType,
          yAxisIndex: effectiveNumCols.length > 1 && idx === 1 ? 1 : 0,
          smooth: seriesType === 'line',
          barMaxWidth: 34,
          itemStyle: seriesType === 'bar' ? { borderRadius: [6, 6, 0, 0] } : undefined,
          data: rows.map((r) => Number(r[col.key] ?? 0)),
        })),
      },
      true
    );
  }, [columns, rows, chartKind, hasRenderableData]);

  if (!hasRenderableData) {
    return (
      <div style={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Empty description="暂无可绘制图表数据" />
      </div>
    );
  }

  return <div ref={containerRef} style={{ width: '100%', height }} />;
}
