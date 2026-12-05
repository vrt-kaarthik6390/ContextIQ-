import { apiClient, unwrapResult } from "@/lib/api/client";
import type {
  ConnectionTestResult,
  DataSourceCreate,
  DataSourceResponse,
  FreshnessReportResponse,
  McpServerCreate,
  McpServerResponse,
  McpServerTestResult,
  McpToolInfo,
  MetadataConnectionTestResult,
  MetadataProviderCreate,
  MetadataProviderResponse,
  ScanResult,
  SyncRunResponse,
} from "./types";

export async function listDataSources(): Promise<DataSourceResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/data-sources"));
}

export async function createDataSource(payload: DataSourceCreate): Promise<DataSourceResponse> {
  return unwrapResult(await apiClient.POST("/api/v1/data-sources", { body: payload }));
}

export async function testDataSource(id: string): Promise<ConnectionTestResult> {
  return unwrapResult(
    await apiClient.POST("/api/v1/data-sources/{data_source_id}/test", {
      params: { path: { data_source_id: id } },
    })
  );
}

export async function scanDataSource(id: string): Promise<ScanResult> {
  return unwrapResult(
    await apiClient.POST("/api/v1/data-sources/{data_source_id}/scan", {
      params: { path: { data_source_id: id } },
    })
  );
}

export async function deleteDataSource(id: string): Promise<void> {
  unwrapResult(
    await apiClient.DELETE("/api/v1/data-sources/{data_source_id}", {
      params: { path: { data_source_id: id } },
    })
  );
}

export async function listMetadataProviders(): Promise<MetadataProviderResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/metadata-providers"));
}

export async function createMetadataProvider(
  payload: MetadataProviderCreate
): Promise<MetadataProviderResponse> {
  return unwrapResult(await apiClient.POST("/api/v1/metadata-providers", { body: payload }));
}

export async function testMetadataProvider(
  id: string
): Promise<MetadataConnectionTestResult> {
  return unwrapResult(
    await apiClient.POST("/api/v1/metadata-providers/{provider_id}/test", {
      params: { path: { provider_id: id } },
    })
  );
}

export async function deleteMetadataProvider(id: string): Promise<void> {
  unwrapResult(
    await apiClient.DELETE("/api/v1/metadata-providers/{provider_id}", {
      params: { path: { provider_id: id } },
    })
  );
}

export async function listMcpServers(): Promise<McpServerResponse[]> {
  return unwrapResult(await apiClient.GET("/api/v1/mcp/servers"));
}

export async function createMcpServer(payload: McpServerCreate): Promise<McpServerResponse> {
  return unwrapResult(await apiClient.POST("/api/v1/mcp/servers", { body: payload }));
}

export async function testMcpServer(id: string): Promise<McpServerTestResult> {
  return unwrapResult(
    await apiClient.POST("/api/v1/mcp/servers/{server_id}/test", {
      params: { path: { server_id: id } },
    })
  );
}

export async function listMcpServerTools(id: string): Promise<McpToolInfo[]> {
  return unwrapResult(
    await apiClient.GET("/api/v1/mcp/servers/{server_id}/tools", {
      params: { path: { server_id: id } },
    })
  );
}

export async function deleteMcpServer(id: string): Promise<void> {
  unwrapResult(
    await apiClient.DELETE("/api/v1/mcp/servers/{server_id}", {
      params: { path: { server_id: id } },
    })
  );
}

export async function triggerContextSync(): Promise<SyncRunResponse[]> {
  return unwrapResult(await apiClient.POST("/api/v1/context/sync", { body: {} }));
}

export async function listSyncRuns(): Promise<SyncRunResponse[]> {
  return unwrapResult(
    await apiClient.GET("/api/v1/context/sync-runs", { params: { query: { limit: 25 } } })
  );
}

export async function getFreshnessReport(): Promise<FreshnessReportResponse> {
  return unwrapResult(await apiClient.GET("/api/v1/context/freshness"));
}
