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
  const [activeView, setActiveView] = useState<'impact' | 'modules' | 'evidence'>('impact');
  const selectedSymbol =
    analysis.changed_symbols.find((symbol) => symbol.node_id === selectedId) ??
    analysis.changed_symbols[0];
  const nodeById = useMemo(
    () => new Map(analysis.dependency_nodes.map((node) => [node.id, node])),
    [analysis.dependency_nodes]
  );

  if (!selectedSymbol) {
    return (
      <div className="space-y-4">
        <div className="rounded-lg border border-app-border bg-app-muted/30 p-5 text-sm text-app-text-secondary">
          No changed symbols remain at the PR head to graph.
        </div>
        <DeletedSymbolImpactPanel impacts={analysis.deleted_symbol_impacts ?? []} />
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
  const impact = (analysis.impact_by_symbol ?? {})[selectedSymbol.node_id];
  const impactedNodes = (impact?.impacted_symbol_ids ?? [])
    .map((id) => nodeById.get(id))
    .filter((node): node is DependencyNode => Boolean(node))
    .sort((left, right) =>
      (impact?.depth_by_symbol[left.id] ?? 0) - (impact?.depth_by_symbol[right.id] ?? 0)
    );
  const selectedTabClass = 'border-indigo-600 bg-indigo-50 text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-200';
  const idleTabClass = 'border-app-border bg-app-surface text-app-text-secondary hover:bg-app-muted';

  return (
    <>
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

      <div className="border-t border-app-border p-4">
        <div className="flex flex-wrap gap-2" role="tablist" aria-label="Dependency details">
          {([
            ['impact', 'Impact surface'],
            ['modules', 'Modules & components'],
            ['evidence', 'Full relationships & evidence'],
          ] as const).map(([view, label]) => (
            <button
              key={view}
              type="button"
              role="tab"
              aria-selected={activeView === view}
              className={`rounded-md border px-3 py-2 text-xs font-semibold transition-colors ${
                activeView === view ? selectedTabClass : idleTabClass
              }`}
              onClick={() => setActiveView(view)}
            >
              {label}
            </button>
          ))}
        </div>

        {activeView === 'impact' && (
          <div className="mt-4 space-y-4" role="tabpanel">
            {impact ? (
              <>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-7">
                  <Metric label="Direct callers" value={impact.direct_caller_count} />
                  <Metric label="Direct callees" value={impact.direct_callee_count} />
                  <Metric label="Impacted symbols" value={impact.impacted_symbol_count} />
                  <Metric label="Impacted files" value={impact.impacted_file_count} />
                  <Metric label="Impacted classes" value={impact.impacted_class_count} />
                  <Metric label="Impacted modules" value={impact.impacted_module_count} />
                  <Metric label="Depth / radius" value={`${impact.impact_depth} / ${impact.impact_radius}`} />
                </div>
                <div className="rounded-lg border border-app-border p-4">
                  <h5 className="text-xs font-bold text-app-text">Reverse impact: consumers of this symbol</h5>
                  {impactedNodes.length ? (
                    <ol className="mt-3 space-y-2">
                      {impactedNodes.map((node) => (
                        <li key={node.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-app-muted/40 px-3 py-2 text-xs">
                          <span className="min-w-0">
                            <strong className="text-app-text">{node.type} {node.name}</strong>
                            <code className="ml-2 break-all text-app-text-secondary">{node.file_path}</code>
                          </span>
                          <span className="shrink-0 rounded-full border border-app-border px-2 py-0.5 text-app-text-secondary">
                            depth {impact.depth_by_symbol[node.id] ?? '—'}
                          </span>
                        </li>
                      ))}
                    </ol>
                  ) : (
                    <p className="mt-2 text-xs text-app-text-secondary">No callers were resolved in the indexed source set.</p>
                  )}
                  <div className="mt-3 flex flex-wrap gap-2 text-[11px] text-app-text-secondary">
                    {Object.entries(impact.breadth_by_depth)
                      .sort(([left], [right]) => Number(left) - Number(right))
                      .map(([depth, breadth]) => (
                        <span key={depth} className="rounded-full border border-app-border px-2.5 py-1">
                          Depth {depth}: {breadth} symbol{breadth === 1 ? '' : 's'}
                        </span>
                      ))}
                  </div>
                </div>
              </>
            ) : (
              <p className="text-sm text-app-text-secondary">
                Impact metrics are unavailable for this symbol. Deleted symbols require a base-commit dependency index.
              </p>
            )}
          </div>
        )}

        {activeView === 'modules' && (
          <div className="mt-4 space-y-4" role="tabpanel">
            <div className="grid gap-4 lg:grid-cols-2">
              <RelationshipGroup
                title="Module dependencies"
                relationships={analysis.module_relationships ?? []}
                names={new Map((analysis.modules ?? []).map((module) => [module.id, module.path]))}
              />
              <RelationshipGroup
                title="Component dependencies"
                relationships={analysis.component_relationships ?? []}
                names={new Map((analysis.components ?? []).map((component) => [component.id, component.name]))}
                emptyMessage="No component mappings were found. Define explicit component path mappings in the repository manifest."
              />
            </div>
            <section className="rounded-lg border border-app-border p-4">
              <h5 className="text-xs font-bold text-app-text">Component → module → symbol structure</h5>
              {(analysis.containment_relationships ?? []).length ? (
                <ul className="mt-3 grid gap-2 sm:grid-cols-2">
                  {analysis.containment_relationships.map((relationship) => {
                    const sourceName =
                      analysis.components?.find((item) => item.id === relationship.source)?.name ??
                      analysis.modules?.find((item) => item.id === relationship.source)?.path ??
                      nodeById.get(relationship.source)?.name ??
                      relationship.source;
                    const targetName =
                      analysis.modules?.find((item) => item.id === relationship.target)?.path ??
                      nodeById.get(relationship.target)?.name ??
                      relationship.target;
                    return (
                      <li key={`${relationship.source}-${relationship.target}`} className="rounded-md bg-app-muted/40 px-3 py-2 text-xs">
                        <span className="font-semibold text-app-text">{sourceName}</span>
                        <span className="mx-2 text-indigo-600 dark:text-indigo-300">contains →</span>
                        <span className="font-semibold text-app-text">{targetName}</span>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <p className="mt-2 text-xs text-app-text-secondary">No containment relationships were derived.</p>
              )}
            </section>
          </div>
        )}

        {activeView === 'evidence' && (
          <div className="mt-4 space-y-2" role="tabpanel">
            <h5 className="text-xs font-bold text-app-text">
              All resolved relationships ({analysis.dependency_edges.length})
            </h5>
            {analysis.dependency_edges.length ? (
              <div className="max-h-[28rem] space-y-2 overflow-auto">
                {analysis.dependency_edges.map((edge) => {
                  const caller = nodeById.get(edge.caller);
                  const callee = nodeById.get(edge.callee);
                  return (
                    <details key={edge.id} className="rounded-md border border-app-border p-3">
                      <summary className="cursor-pointer text-xs text-app-text">
                        <span className="font-semibold">{caller?.name ?? edge.caller}</span>
                        <span className="mx-2 text-indigo-600 dark:text-indigo-300">calls →</span>
                        <span className="font-semibold">{callee?.name ?? edge.callee}</span>
                        <ConfidenceBadge confidence={edge.confidence} />
                      </summary>
                      <div className="mt-3 grid gap-2 text-xs text-app-text-secondary sm:grid-cols-2">
                        <p>Resolution: <code>{edge.resolution_method}</code></p>
                        <p>Source: <code>{edge.evidence.file_path}:{edge.evidence.start_line}</code></p>
                        <p>Target: <code>{edge.evidence.target_file_path ?? callee?.file_path ?? 'unknown'}</code></p>
                        <p className="sm:col-span-2">Call: <code className="break-all">{edge.evidence.statement}</code></p>
                        {edge.evidence.import_statement && (
                          <p className="sm:col-span-2">Import evidence: <code>{edge.evidence.import_statement}</code></p>
                        )}
                      </div>
                    </details>
                  );
                })}
              </div>
            ) : (
              <p className="text-sm text-app-text-secondary">No resolved call relationships were found.</p>
            )}
          </div>
        )}
      </div>
    </section>
    <DeletedSymbolImpactPanel impacts={analysis.deleted_symbol_impacts ?? []} />
    </>
  );
};

const DeletedSymbolImpactPanel: React.FC<{
  impacts: DependencyAnalysisResult['deleted_symbol_impacts'];
}> = ({ impacts }) => {
  if (!impacts.length) return null;

  return (
    <section className="surface-card space-y-3 p-4" aria-labelledby="deleted-symbol-impact-heading">
      <div>
        <h4 id="deleted-symbol-impact-heading" className="text-sm font-bold text-app-text">
          Deleted symbol impact from the PR base
        </h4>
        <p className="mt-1 text-xs text-app-text-secondary">
          Callers are reconstructed from the base commit so deleted symbols retain their previous impact context.
        </p>
      </div>
      {impacts.map((item) => (
        <details key={item.symbol.node_id} className="rounded-lg border border-amber-300 p-3 dark:border-amber-900/70">
          <summary className="cursor-pointer text-xs font-semibold text-app-text">
            Deleted {item.symbol.type} {item.symbol.name} · {item.symbol.file_path}
            <span className="ml-2 font-normal text-app-text-secondary">
              {item.impact?.impacted_symbol_count ?? 0} impacted symbol(s)
            </span>
          </summary>
          {item.impact ? (
            <div className="mt-3 space-y-3">
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <Metric label="Direct callers" value={item.impact.direct_caller_count} />
                <Metric label="Impacted files" value={item.impact.impacted_file_count} />
                <Metric label="Impacted modules" value={item.impact.impacted_module_count} />
                <Metric label="Impact depth" value={item.impact.impact_depth} />
              </div>
              <ul className="space-y-1">
                {item.caller_nodes.map((node) => (
                  <li key={node.id} className="rounded bg-app-muted/40 px-3 py-2 text-xs">
                    <strong className="text-app-text">{node.type} {node.name}</strong>
                    <code className="ml-2 break-all text-app-text-secondary">
                      {node.file_path}:{node.start_line}
                    </code>
                  </li>
                ))}
              </ul>
              {item.relationships.map((edge) => (
                <p key={edge.id} className="text-[11px] text-app-text-secondary">
                  <code>{edge.evidence.file_path}:{edge.evidence.start_line}</code>
                  <span className="mx-1">·</span>
                  <code>{edge.evidence.statement}</code>
                </p>
              ))}
            </div>
          ) : (
            <p className="mt-2 text-xs text-app-text-secondary">
              The base symbol was parsed, but no dependency context could be resolved for it.
            </p>
          )}
        </details>
      ))}
    </section>
  );
};

const Metric: React.FC<{ label: string; value: string | number }> = ({ label, value }) => (
  <div className="rounded-md border border-app-border bg-app-muted/30 p-3">
    <p className="text-[10px] font-semibold uppercase tracking-wide text-app-text-secondary">{label}</p>
    <p className="mt-1 text-base font-bold text-app-text">{value}</p>
  </div>
);

const ConfidenceBadge: React.FC<{ confidence: string }> = ({ confidence }) => {
  const className = confidence === 'HIGH'
    ? 'border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200'
    : confidence === 'MEDIUM'
      ? 'border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200'
      : 'border-slate-300 bg-slate-50 text-slate-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200';

  return (
    <span className={`ml-2 inline-flex rounded-full border px-2 py-0.5 text-[9px] font-bold ${className}`}>
      {confidence}
    </span>
  );
};

const RelationshipGroup: React.FC<{
  title: string;
  relationships: Array<{
    source: string;
    target: string;
    relationship_type: string;
    edge_count: number;
  }>;
  names: Map<string, string>;
  emptyMessage?: string;
}> = ({ title, relationships, names, emptyMessage = 'No cross-boundary relationships were resolved.' }) => (
  <section className="rounded-lg border border-app-border p-4">
    <h5 className="text-xs font-bold text-app-text">{title}</h5>
    {relationships.length ? (
      <ul className="mt-3 space-y-2">
        {relationships.map((relationship) => (
          <li
            key={`${relationship.source}-${relationship.target}`}
            className="rounded-md bg-app-muted/40 px-3 py-2 text-xs"
          >
            <span className="font-semibold text-app-text">{names.get(relationship.source) ?? relationship.source}</span>
            <span className="mx-2 text-indigo-600 dark:text-indigo-300">depends on →</span>
            <span className="font-semibold text-app-text">{names.get(relationship.target) ?? relationship.target}</span>
            <span className="ml-2 text-app-text-secondary">({relationship.edge_count} call{relationship.edge_count === 1 ? '' : 's'})</span>
          </li>
        ))}
      </ul>
    ) : (
      <p className="mt-2 text-xs text-app-text-secondary">{emptyMessage}</p>
    )}
  </section>
);
