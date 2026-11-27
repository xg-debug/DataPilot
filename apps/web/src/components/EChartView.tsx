import { useEffect, useRef } from 'react';
import * as echarts from 'echarts';
import type { ChartKind, QueryResultSnapshot } from '../types/domain';

interface EChartViewProps {
  result: QueryResultSnapshot;
  chartKind: ChartKind;
  height?: number;
}

export function EChartView({ result, chartKind, height = 270 }: EChartViewProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const instanceRef = useRef<echarts.ECharts | null>(null);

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
  }, []);

  useEffect(() => {
    const chart = instanceRef.current;
    if (!chart) return;

    const dimCol = result.columns.find((c) => c.type === 'text' || c.type === 'date') || result.columns[0];
    const numCols = result.columns.filter((c) => c.type === 'number');
    const primaryNum = numCols[0] || result.columns[1];
    const xData = result.rows.map((r) => String(r[dimCol.key] ?? ''));

    if (chartKind === 'pie' && primaryNum) {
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
              data: result.rows.map((r) => ({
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
    const colors = ['#2563EB', '#10B981', '#F59E0B'];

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
        yAxis: numCols.length > 1
          ? [
              { type: 'value', name: numCols[0].title, splitLine: { lineStyle: { color: '#F1F5F9' } } },
              { type: 'value', name: numCols[1].title, splitLine: { show: false } },
            ]
          : [{ type: 'value', splitLine: { lineStyle: { color: '#F1F5F9' } } }],
        series: numCols.map((col, idx) => ({
          name: col.title,
          type: seriesType,
          yAxisIndex: numCols.length > 1 && idx === 1 ? 1 : 0,
          smooth: seriesType === 'line',
          barMaxWidth: 34,
          itemStyle: seriesType === 'bar' ? { borderRadius: [6, 6, 0, 0] } : undefined,
          data: result.rows.map((r) => Number(r[col.key] ?? 0)),
        })),
      },
      true
    );
  }, [result, chartKind]);

  return <div ref={containerRef} style={{ width: '100%', height }} />;
}
