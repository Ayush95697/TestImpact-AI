import React, { useMemo, useState } from 'react';
import type { DependencyAnalysisResult, DependencyNode } from '../../types/api';

const MAX_NEIGHBORS = 5;
const NODE_WIDTH = 190;
const NODE_HEIGHT = 58;

interface PositionedNode {
  node: DependencyNode;
  x: number;
  y: number;
  direction: 'caller' | 'changed' | 'callee';
}

export const DependencyGraph: React.FC<{ analysis: DependencyAnalysisResult }> = ({
  analysis,
}) => {
  const [selectedId, setSelectedId] = useState(
    analysis.changed_symbols[0]?.node_id ?? ''
  );
  const selectedSymbol =
    analysis.changed_symbols.find((symbol) => symbol.node_id === selectedId) ??
    analysis.changed_symbols[0];
  const nodeById = useMemo(
    () => new Map(analysis.dependency_nodes.map((node) => [node.id, node])),
    [analysis.dependency_nodes]
  );

  if (!selectedSymbol) {
    return (
      <div className="rounded-lg border border-app-border bg-app-muted/30 p-5 text-sm text-app-text-secondary">
        No changed symbols were resolved, so there is no changed-symbol call graph to display.
      </div>
    );
  }

  const callers = (analysis.direct_callers[selectedSymbol.node_id] ?? [])
    .slice(0, MAX_NEIGHBORS)
    .map((id) => nodeById.get(id))
    .filter((node): node is DependencyNode => Boolean(node));
  const callees = (analysis.direct_callees[selectedSymbol.node_id] ?? [])
    .slice(0, MAX_NEIGHBORS)
    .map((id) => nodeById.get(id))
    .filter((node): node is DependencyNode => Boolean(node));
  const changedNode = nodeById.get(selectedSymbol.node_id);

  if (!changedNode) {
    return (
      <div className="rounded-lg border border-app-border bg-app-muted/30 p-5 text-sm text-app-text-secondary">
        The selected changed symbol is not present in the persisted dependency index.
      </div>
    );
  }

  const height = Math.max(220, Math.max(callers.length, callees.length, 1) * 90);
  const changedPosition: PositionedNode = {
    node: changedNode,
    x: 365,
    y: height / 2 - NODE_HEIGHT / 2,
    direction: 'changed',
  };
  const callerPositions = callers.map((node, index): PositionedNode => ({
    node,
    x: 25,
    y: ((index + 0.5) * height) / callers.length - NODE_HEIGHT / 2,
    direction: 'caller',
  }));
  const calleePositions = callees.map((node, index): PositionedNode => ({
    node,
    x: 700,
    y: ((index + 0.5) * height) / callees.length - NODE_HEIGHT / 2,
    direction: 'callee',
  }));
  const graphNodes = [...callerPositions, changedPosition, ...calleePositions];
  const selectedCallers = analysis.direct_callers[selectedSymbol.node_id] ?? [];
  const selectedCallees = analysis.direct_callees[selectedSymbol.node_id] ?? [];

  return (
    <section className="surface-card overflow-hidden" aria-labelledby="dependency-graph-heading">
      <div className="flex flex-col gap-3 border-b border-app-border p-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h4 id="dependency-graph-heading" className="text-sm font-bold text-app-text">
            Direct call relationships
          </h4>
          <p className="mt-1 text-xs text-app-text-secondary">
            Showing direct callers and callees of a changed symbol from the persisted repository index.
          </p>
        </div>
        <label className="block sm:min-w-64">
          <span className="field-label">Changed symbol</span>
          <select
            className="input-field"
            value={selectedSymbol.node_id}
            onChange={(event) => setSelectedId(event.target.value)}
          >
            {analysis.changed_symbols.map((symbol) => (
              <option key={symbol.node_id} value={symbol.node_id}>
                {symbol.name} · {symbol.change_type} · {symbol.file_path}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="flex flex-wrap gap-2 px-4 pt-4 text-xs text-app-text-secondary">
        <span className="rounded-full border border-app-border px-2.5 py-1">
          {selectedCallers.length} direct caller{selectedCallers.length === 1 ? '' : 's'}
        </span>
        <span className="rounded-full border border-app-border px-2.5 py-1">
          {selectedCallees.length} direct callee{selectedCallees.length === 1 ? '' : 's'}
        </span>
        {selectedCallers.length > MAX_NEIGHBORS || selectedCallees.length > MAX_NEIGHBORS ? (
          <span className="rounded-full border border-amber-300 bg-amber-50 px-2.5 py-1 text-amber-800 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200">
            Graph view is limited to {MAX_NEIGHBORS} neighbors on each side.
          </span>
        ) : null}
      </div>

      <div className="overflow-x-auto p-4">
        <svg
          viewBox={`0 0 920 ${height}`}
          role="img"
          aria-label={`Direct callers and callees for ${selectedSymbol.name}`}
          className="mx-auto min-w-[760px] max-w-full"
          style={{ height: `${height}px` }}
        >
          <defs>
            <marker
              id="dependency-arrow"
              markerWidth="8"
              markerHeight="8"
              refX="7"
              refY="4"
              orient="auto"
            >
              <path d="M0,0 L8,4 L0,8 z" className="fill-indigo-500" />
            </marker>
          </defs>
          {callerPositions.map((position) => (
            <line
              key={`caller-${position.node.id}`}
              x1={position.x + NODE_WIDTH}
              y1={position.y + NODE_HEIGHT / 2}
              x2={changedPosition.x - 8}
              y2={changedPosition.y + NODE_HEIGHT / 2}
              className="stroke-indigo-400"
              strokeWidth="2"
              markerEnd="url(#dependency-arrow)"
            >
              <title>
                {position.node.file_path}:{position.node.start_line} calls {changedNode.name}
              </title>
            </line>
          ))}
          {calleePositions.map((position) => (
            <line
              key={`callee-${position.node.id}`}
              x1={changedPosition.x + NODE_WIDTH}
              y1={changedPosition.y + NODE_HEIGHT / 2}
              x2={position.x - 8}
              y2={position.y + NODE_HEIGHT / 2}
              className="stroke-indigo-400"
              strokeWidth="2"
              markerEnd="url(#dependency-arrow)"
            >
              <title>
                {changedNode.name} calls {position.node.name} at {position.node.file_path}:
                {position.node.start_line}
              </title>
            </line>
          ))}
          {graphNodes.map(({ node, x, y, direction }) => (
            <g key={node.id} transform={`translate(${x}, ${y})`}>
              <title>
                {node.name} · {node.file_path}:{node.start_line} · {node.type}
              </title>
              <rect
                width={NODE_WIDTH}
                height={NODE_HEIGHT}
                rx="9"
                className={
                  direction === 'changed'
                    ? 'fill-indigo-600 stroke-indigo-400'
                    : 'fill-app-surface stroke-app-border-strong'
                }
                strokeWidth="1.5"
              />
              <text
                x="12"
                y="23"
                className={
                  direction === 'changed'
                    ? 'fill-white text-[12px] font-semibold'
                    : 'fill-app-text text-[12px] font-semibold'
                }
              >
                {node.name.length > 23 ? `${node.name.slice(0, 20)}...` : node.name}
              </text>
              <text
                x="12"
                y="42"
                className={
                  direction === 'changed'
                    ? 'fill-indigo-100 text-[9px]'
                    : 'fill-app-text-secondary text-[9px]'
                }
              >
                {node.file_path.length > 31
                  ? `...${node.file_path.slice(-28)}`
                  : node.file_path}
                :{node.start_line}
              </text>
            </g>
          ))}
          {!callers.length && (
            <text x="30" y="24" className="fill-app-text-secondary text-[11px]">
              No resolved callers
            </text>
          )}
          {!callees.length && (
            <text x="700" y="24" className="fill-app-text-secondary text-[11px]">
              No resolved callees
            </text>
          )}
        </svg>
      </div>
    </section>
  );
};
