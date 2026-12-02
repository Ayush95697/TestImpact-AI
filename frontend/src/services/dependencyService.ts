import { apiClient } from './api';
import type {
  DependencyAnalysisResult,
  DependencyComponentsResult,
  DependencyEdge,
  DependencyImpactMetrics,
  DependencyModulesResult,
  DependencyTraversalResult,
} from '../types/api';

export const dependencyService = {
  async getGraph(jobId: string): Promise<DependencyAnalysisResult> {
    const response = await apiClient.get<DependencyAnalysisResult>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies`
    );
    return response.data;
  },

  async getImpact(
    jobId: string,
    symbolId: string
  ): Promise<{ symbol_id: string } & DependencyImpactMetrics> {
    const response = await apiClient.get<{ symbol_id: string } & DependencyImpactMetrics>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies/impact`,
      { params: { symbol_id: symbolId } }
    );
    return response.data;
  },

  async traverse(
    jobId: string,
    symbolId: string,
    direction: 'callers' | 'callees' = 'callers',
    maxDepth = 5
  ): Promise<DependencyTraversalResult> {
    const response = await apiClient.get<DependencyTraversalResult>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies/traverse`,
      { params: { symbol_id: symbolId, direction, max_depth: maxDepth } }
    );
    return response.data;
  },

  async getEvidence(jobId: string, edgeId: string): Promise<DependencyEdge> {
    const response = await apiClient.get<DependencyEdge>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies/evidence`,
      { params: { edge_id: edgeId } }
    );
    return response.data;
  },

  async getModules(jobId: string): Promise<DependencyModulesResult> {
    const response = await apiClient.get<DependencyModulesResult>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies/modules`
    );
    return response.data;
  },

  async getComponents(jobId: string): Promise<DependencyComponentsResult> {
    const response = await apiClient.get<DependencyComponentsResult>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies/components`
    );
    return response.data;
  },

  async getAmbiguities(jobId: string): Promise<{
    ambiguous: DependencyAnalysisResult['unresolved_relationships'];
    unresolved: DependencyAnalysisResult['unresolved_relationships'];
  }> {
    const response = await apiClient.get<{
      ambiguous: DependencyAnalysisResult['unresolved_relationships'];
      unresolved: DependencyAnalysisResult['unresolved_relationships'];
    }>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies/ambiguities`
    );
    return response.data;
  },

  async getMetrics(
    jobId: string,
    symbolId?: string
  ): Promise<{
    graph: DependencyAnalysisResult['graph_metrics'];
    symbols: Record<string, DependencyImpactMetrics | null>;
  }> {
    const response = await apiClient.get<{
      graph: DependencyAnalysisResult['graph_metrics'];
      symbols: Record<string, DependencyImpactMetrics | null>;
    }>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/dependencies/metrics`,
      { params: symbolId ? { symbol_id: symbolId } : undefined }
    );
    return response.data;
  },
};
