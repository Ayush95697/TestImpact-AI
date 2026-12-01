import { apiClient } from './api';
import type {
  AnalyzePullRequestRequest,
  AnalysisJobAcceptedResponse,
  AnalysisJobResultsResponse,
  AnalysisJobStatusResponse,
  GitHubConnectionResponse,
  ImportedPullRequest,
  Repository,
  RepositoryCreate,
} from '../types/api';

export const githubService = {
  async listRepositories(): Promise<Repository[]> {
    const response = await apiClient.get<Repository[]>('/repositories');
    return response.data;
  },

  async createRepository(payload: RepositoryCreate): Promise<Repository> {
    const response = await apiClient.post<Repository>('/repositories', payload);
    return response.data;
  },

  async deleteRepository(repositoryId: number): Promise<void> {
    await apiClient.delete(`/repositories/${repositoryId}`);
  },

  async checkConnection(repository?: string): Promise<GitHubConnectionResponse> {
    const response = await apiClient.get<GitHubConnectionResponse>('/github/connection', {
      params: repository ? { repository } : undefined,
    });
    return response.data;
  },

  async analyzePullRequest(payload: AnalyzePullRequestRequest): Promise<AnalysisJobAcceptedResponse> {
    const response = await apiClient.post<AnalysisJobAcceptedResponse>('/analyze-pr', payload);
    return response.data;
  },

  async getAnalysisJobStatus(jobId: string): Promise<AnalysisJobStatusResponse> {
    const response = await apiClient.get<AnalysisJobStatusResponse>(
      `/analysis-jobs/${encodeURIComponent(jobId)}`
    );
    return response.data;
  },

  async getAnalysisJobResults(jobId: string): Promise<AnalysisJobResultsResponse> {
    const response = await apiClient.get<AnalysisJobResultsResponse>(
      `/analysis-jobs/${encodeURIComponent(jobId)}/results`
    );
    return response.data;
  },

  async getImportedPullRequest(
    repositoryId: number,
    prNumber: number
  ): Promise<ImportedPullRequest> {
    const response = await apiClient.get<ImportedPullRequest>(
      `/repositories/${repositoryId}/pull-requests/${prNumber}`
    );
    return response.data;
  },
};
