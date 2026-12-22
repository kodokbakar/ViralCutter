import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  Cloud,
  HardDrive,
  Download,
  Upload,
  RefreshCw,
  Search,
  CheckCircle2,
  AlertCircle,
  AlertTriangle,
  FileVideo,
  FolderArchive,
  Loader2,
  ArrowRight,
  XCircle,
} from 'lucide-react';
import { gdriveApi } from '../api/client';
import type {
  GDriveStatusResponse,
  GDriveVideoItem,
  GDriveImportRequest,
  GDriveImportResponse,
  GDriveExportResponse,
  GDriveTransferMode,
  GDriveTransferStatusResponse,
} from '../api/types';

export interface GDriveTabProps {
  onSelectVideo?: (videoPath: string, projectName?: string) => void;
  defaultProjectName?: string;
}

const MIN_DISK_MARGIN_BYTES = 512 * 1024 * 1024;
const TERMINAL_TRANSFER_STATUSES = new Set(['completed', 'failed', 'cancelled']);

function formatBytes(bytes?: number | null): string {
  if (bytes == null || bytes < 0) return 'unknown size';
  if (bytes === 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return idx === 0 ? `${val} B` : `${val.toFixed(1)} ${units[idx]}`;
}

function isRelativeRemotePath(path?: string | null): boolean {
  if (!path) return false;
  const trimmed = path.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith('/') || trimmed.startsWith('\\')) return false;
  if (/^[A-Za-z]:/.test(trimmed)) return false;
  return true;
}

export const GDriveTab: React.FC<GDriveTabProps> = ({
  onSelectVideo,
  defaultProjectName = '',
}) => {
  // Status State
  const [status, setStatus] = useState<GDriveStatusResponse | null>(null);
  const [statusLoading, setStatusLoading] = useState<boolean>(false);

  // Video Browser / Picker State
  const [videos, setVideos] = useState<GDriveVideoItem[]>([]);
  const [loadingVideos, setLoadingVideos] = useState<boolean>(false);
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [selectedVideo, setSelectedVideo] = useState<GDriveVideoItem | null>(null);
  const [selectedRemote, setSelectedRemote] = useState<string>('');

  // Import State
  const [transferMode, setTransferMode] = useState<GDriveTransferMode>('symlink');
  const [importProjectName, setImportProjectName] = useState<string>('');
  const [isImporting, setIsImporting] = useState<boolean>(false);
  const [importResult, setImportResult] = useState<GDriveImportResponse | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [activeTransfer, setActiveTransfer] = useState<GDriveTransferStatusResponse | null>(null);
  const [isCancelling, setIsCancelling] = useState<boolean>(false);
  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const mountedRef = useRef<boolean>(true);

  // Export / Backup State
  const [exportProjectName, setExportProjectName] = useState<string>(defaultProjectName);
  const [destinationFolder, setDestinationFolder] = useState<string>('ViralCutter_Backups');
  const [isExporting, setIsExporting] = useState<boolean>(false);
  const [exportResult, setExportResult] = useState<GDriveExportResponse | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const stopPolling = useCallback(() => {
    if (pollIntervalRef.current !== null) {
      clearInterval(pollIntervalRef.current);
      pollIntervalRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopPolling();
    };
  }, [stopPolling]);

  // Determine available transfer modes from status
  const availableModes = status?.available_modes ?? (status?.mode && status.mode !== 'unconfigured' ? [status.mode] : []);
  const canSymlink = status?.mode === 'colab_mount' || availableModes.includes('colab_mount');
  const canRclone = Boolean(status?.rclone_available || availableModes.includes('rclone'));
  const canOAuth = status?.mode === 'oauth' || availableModes.includes('oauth');
  const rcloneRemotes = status?.rclone_remotes ?? [];

  // Load Status
  const fetchStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const res = await gdriveApi.getStatus();
      if (!mountedRef.current) return;
      setStatus(res);

      const remotes = res.rclone_remotes ?? [];
      if (remotes.length > 0) {
        setSelectedRemote((prev) => (prev && remotes.includes(prev) ? prev : remotes[0]));
      } else {
        setSelectedRemote('');
      }

      const modes = res.available_modes ?? (res.mode && res.mode !== 'unconfigured' ? [res.mode] : []);
      if (res.mode === 'colab_mount' || modes.includes('colab_mount')) {
        setTransferMode((prev) => (prev === 'rclone' && res.rclone_available ? 'rclone' : 'symlink'));
      } else if (res.rclone_available || modes.includes('rclone')) {
        setTransferMode('rclone');
      } else if (res.mode === 'oauth' || modes.includes('oauth')) {
        setTransferMode('oauth');
      }
    } catch {
      if (!mountedRef.current) return;
      setStatus({
        available: false,
        mode: 'unconfigured',
        message: 'Could not connect to Google Drive service',
      });
    } finally {
      if (mountedRef.current) {
        setStatusLoading(false);
      }
    }
  }, []);

  // Load Videos List
  const fetchVideos = useCallback(
    async (query = '', forceRefresh = false, modeOverride?: string, remoteOverride?: string) => {
      setLoadingVideos(true);
      try {
        const params: {
          query?: string;
          force_refresh?: boolean;
          mode?: string;
          remote?: string;
        } = {
          query: query.trim() || undefined,
          force_refresh: forceRefresh,
        };
        if (modeOverride) {
          params.mode = modeOverride;
        }
        if (remoteOverride) {
          params.remote = remoteOverride;
        }
        const items = await gdriveApi.listVideos(params);
        if (mountedRef.current) {
          setVideos(items);
        }
      } catch {
        if (mountedRef.current) {
          setVideos([]);
        }
      } finally {
        if (mountedRef.current) {
          setLoadingVideos(false);
        }
      }
    },
    []
  );

  useEffect(() => {
    fetchStatus();
    fetchVideos();
  }, [fetchStatus, fetchVideos]);

  // Poll active rclone transfer every 1000ms
  const startPollingTransfer = useCallback(
    (transferId: string) => {
      stopPolling();
      let stopped = false;

      const pollOnce = async () => {
        if (stopped || !mountedRef.current) return;
        try {
          const tx = await gdriveApi.getTransferStatus(transferId);
          if (stopped || !mountedRef.current) return;
          setActiveTransfer(tx);

          if (TERMINAL_TRANSFER_STATUSES.has(tx.status)) {
            stopped = true;
            stopPolling();
            setIsImporting(false);
            setIsCancelling(false);
            if (tx.status === 'completed' && tx.video_path) {
              setImportResult({
                status: 'imported',
                video_path: tx.video_path,
                project_folder: tx.project_folder || '',
                transfer_id: tx.transfer_id,
                mode: tx.mode,
                disk_warning: tx.disk_warning,
              });
            } else if (tx.status === 'failed') {
              setImportError(tx.error || 'rclone transfer failed');
            } else if (tx.status === 'cancelled') {
              setImportError('Transfer cancelled');
            }
          }
        } catch (err: unknown) {
          if (stopped || !mountedRef.current) return;
          stopped = true;
          stopPolling();
          setIsImporting(false);
          setIsCancelling(false);
          const msg = err instanceof Error ? err.message : 'Failed to poll transfer status';
          setImportError(msg);
        }
      };

      void pollOnce();
      pollIntervalRef.current = setInterval(() => {
        void pollOnce();
      }, 1000);
    },
    [stopPolling]
  );

  // Handle remote selector change
  const handleRemoteChange = (newRemote: string) => {
    setSelectedRemote(newRemote);
    setSelectedVideo(null);
    void fetchVideos(searchQuery, false, 'rclone', newRemote);
  };

  // Handle transfer mode change
  const handleTransferModeChange = (nextMode: GDriveTransferMode) => {
    setTransferMode(nextMode);
    setSelectedVideo(null);
    setImportError(null);
    setImportResult(null);
    if (nextMode === 'rclone') {
      if (rcloneRemotes.length > 0) {
        const remoteToUse =
          selectedRemote && rcloneRemotes.includes(selectedRemote)
            ? selectedRemote
            : rcloneRemotes[0];
        if (remoteToUse !== selectedRemote) {
          setSelectedRemote(remoteToUse);
        }
        void fetchVideos(searchQuery, false, 'rclone', remoteToUse);
      } else {
        setSelectedRemote('');
        setVideos([]);
        setLoadingVideos(false);
      }
    } else if (nextMode === 'symlink') {
      void fetchVideos(searchQuery, false, 'colab_mount');
    } else if (nextMode === 'oauth') {
      void fetchVideos(searchQuery, false, 'oauth');
    }
  };

  // Handle Video Selection
  const handleSelectVideo = (item: GDriveVideoItem) => {
    setSelectedVideo(item);
    setImportError(null);
    setImportResult(null);
    if (!importProjectName) {
      setImportProjectName(item.name.replace(/\.[^/.]+$/, ''));
    }
    if (item.source_mode === 'rclone' && item.remote) {
      setSelectedRemote(item.remote);
      setTransferMode('rclone');
    }
  };

  // Cancel active transfer
  const handleCancelTransfer = async () => {
    if (!activeTransfer || isCancelling) return;
    setIsCancelling(true);
    try {
      const res = await gdriveApi.cancelTransfer(activeTransfer.transfer_id);
      if (!mountedRef.current) return;
      stopPolling();
      setActiveTransfer((prev) => (prev ? { ...prev, status: res.status } : null));
      setIsImporting(false);
      setImportError(res.message || 'Transfer cancelled');
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Failed to cancel transfer';
      setImportError(msg);
    } finally {
      if (mountedRef.current) {
        setIsCancelling(false);
      }
    }
  };

  // Trigger Video Import
  const handleImport = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedVideo) return;

    const payload: GDriveImportRequest = {
      file_id: selectedVideo.id,
      file_path: selectedVideo.path || undefined,
      project_name: importProjectName.trim() || undefined,
    };

    const isRcloneMode = transferMode === 'rclone';
    const isRcloneItem = selectedVideo.source_mode === 'rclone';

    if (isRcloneItem && !isRcloneMode) {
      setImportError('Selected file is from an rclone remote. Switch Transfer Method to rclone to import it.');
      return;
    }

    if (isRcloneMode) {
      if (rcloneRemotes.length === 0) {
        setImportError(
          'rclone is installed, but no remote is configured yet. Run rclone config in Colab or use Symlink.'
        );
        return;
      }
      if (!isRcloneItem) {
        setImportError(
          'Selected file is not from an rclone remote. Switch to Symlink mode or pick a file from an rclone remote.'
        );
        return;
      }
      const targetRemote = (selectedVideo.remote || selectedRemote || '').trim();
      if (!targetRemote) {
        setImportError('No rclone remote selected. Choose a configured remote before importing.');
        return;
      }
      const targetRemotePath = (selectedVideo.path || '').trim();
      if (!isRelativeRemotePath(targetRemotePath)) {
        setImportError(
          'Selected item does not have a valid relative rclone remote path and cannot be imported via rclone.'
        );
        return;
      }
      payload.transfer_mode = 'rclone';
      payload.remote = targetRemote;
      payload.remote_path = targetRemotePath;
      if (selectedVideo.size != null) {
        payload.expected_size = selectedVideo.size;
      }
    } else if (transferMode === 'oauth' && !selectedVideo.path) {
      payload.transfer_mode = 'oauth';
    }

    setIsImporting(true);
    setImportError(null);
    setImportResult(null);
    setActiveTransfer(null);

    try {
      const res = await gdriveApi.importVideo(payload);
      if (!mountedRef.current) return;

      if (res.transfer_id && (res.status === 'queued' || res.status === 'running')) {
        setActiveTransfer({
          transfer_id: res.transfer_id,
          status: res.status,
          mode: res.mode || 'rclone',
          remote: payload.remote || '',
          remote_path: payload.remote_path || '',
          filename: selectedVideo.name,
          bytes_transferred: 0,
          total_bytes: res.bytes_total ?? selectedVideo.size ?? null,
          percent: 0,
          project_folder: res.project_folder,
          started_at: new Date().toISOString(),
          disk_warning: res.disk_warning,
        });
        startPollingTransfer(res.transfer_id);
        return;
      }

      setImportResult(res);
      setIsImporting(false);
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Import failed';
      setImportError(msg);
      setIsImporting(false);
    }
  };

  // Trigger Backup / Export to Drive
  const handleExport = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!exportProjectName.trim()) {
      setExportError('Please enter a project name to export');
      return;
    }

    setIsExporting(true);
    setExportError(null);
    setExportResult(null);

    try {
      const res = await gdriveApi.exportToDrive({
        project_name: exportProjectName.trim(),
        destination_folder: destinationFolder.trim() || undefined,
      });
      setExportResult(res);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Export failed';
      setExportError(msg);
    } finally {
      setIsExporting(false);
    }
  };

  // Pre-flight client-side disk warning for rclone
  let diskBanner: { level: 'amber' | 'red'; message: string } | null = null;
  if (activeTransfer?.disk_warning) {
    diskBanner = { level: 'amber', message: activeTransfer.disk_warning };
  } else if (importResult?.disk_warning) {
    diskBanner = { level: 'amber', message: importResult.disk_warning };
  } else if (
    transferMode === 'rclone' &&
    status?.disk_free_bytes != null &&
    selectedVideo?.size != null
  ) {
    const free = status.disk_free_bytes;
    const needed = selectedVideo.size;
    const margin = Math.max(MIN_DISK_MARGIN_BYTES, Math.floor(needed * 0.05));
    if (free < needed) {
      diskBanner = {
        level: 'red',
        message: `Insufficient disk space: ${formatBytes(free)} free, need ${formatBytes(needed)}.`,
      };
    } else if (free < needed + margin) {
      diskBanner = {
        level: 'amber',
        message: `Low disk space: ${formatBytes(free)} free for ${formatBytes(needed)} download.`,
      };
    }
  }

  const isTransferActive = Boolean(
    activeTransfer && !TERMINAL_TRANSFER_STATUSES.has(activeTransfer.status)
  );
  const isRcloneSelectionInvalid =
    transferMode === 'rclone' &&
    (!selectedRemote || !selectedVideo || selectedVideo.source_mode !== 'rclone');
  const isImportDisabled =
    !selectedVideo || isImporting || isTransferActive || isRcloneSelectionInvalid;

  return (
    <div className="space-y-6">
      {/* 1. Status Banner */}
      <div className="bg-zinc-900 border border-zinc-800 rounded-xl p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-center space-x-3">
          <Cloud className="h-6 w-6 text-red-400" />
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-semibold text-white">Google Drive Integration</h2>
              {status?.available ? (
                <span className="flex items-center space-x-1 px-2 py-0.5 rounded-full text-xs font-medium bg-emerald-950/80 text-emerald-300 border border-emerald-800">
                  <CheckCircle2 className="h-3 w-3" />
                  <span>Available ({status.mode})</span>
                </span>
              ) : (
                <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-zinc-800 text-zinc-400 border border-zinc-700">
                  {status?.mode || 'Unconfigured'}
                </span>
              )}
              {status?.rclone_available !== undefined && (
                <span
                  data-testid="rclone-status-chip"
                  className={`px-2 py-0.5 rounded-full text-xs font-medium border ${
                    status.rclone_available
                      ? 'bg-sky-950/80 text-sky-300 border-sky-800'
                      : 'bg-zinc-800 text-zinc-400 border-zinc-700'
                  }`}
                >
                  {status.rclone_available
                    ? `rclone (${rcloneRemotes.length} remote${rcloneRemotes.length === 1 ? '' : 's'})`
                    : 'rclone unavailable'}
                </span>
              )}
              {status?.disk_free_formatted && (
                <span
                  data-testid="gdrive-disk-free"
                  className="px-2 py-0.5 rounded-full text-xs font-mono bg-zinc-800 text-zinc-300 border border-zinc-700"
                >
                  Free: {status.disk_free_formatted}
                </span>
              )}
            </div>
            <p className="text-xs text-zinc-400 mt-0.5">{status?.message || 'Checking status...'}</p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => {
            fetchStatus();
            if (transferMode === 'rclone' && !selectedRemote) {
              setVideos([]);
              return;
            }
            fetchVideos(
              searchQuery,
              true,
              transferMode === 'rclone' ? 'rclone' : undefined,
              transferMode === 'rclone' && selectedRemote ? selectedRemote : undefined
            );
          }}
          disabled={statusLoading || loadingVideos}
          className="flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-xs font-medium text-zinc-200 transition-colors"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${statusLoading || loadingVideos ? 'animate-spin' : ''}`} />
          <span>Refresh</span>
        </button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* 2. Google Drive Video Browser & Folder Picker */}
        <div className="lg:col-span-7 space-y-4">
          <div className="bg-zinc-900 border border-zinc-800 rounded-xl p-5 space-y-4">
            <div className="flex items-center justify-between border-b border-zinc-800 pb-3">
              <div className="flex items-center space-x-2">
                <HardDrive className="h-5 w-5 text-red-400" />
                <h3 className="text-sm font-semibold text-white">Drive Video Picker</h3>
              </div>
              <span className="text-xs text-zinc-500 font-mono">{videos.length} videos found</span>
            </div>

            {/* Remote Selector (when rclone remotes exist) */}
            {rcloneRemotes.length > 0 && (
              <div className="flex items-center space-x-2">
                <label
                  htmlFor="gdrive-rclone-remote"
                  className="text-xs font-medium text-zinc-300 shrink-0"
                >
                  rclone Remote
                </label>
                <select
                  id="gdrive-rclone-remote"
                  data-testid="rclone-remote-select"
                  value={selectedRemote}
                  onChange={(e) => handleRemoteChange(e.target.value)}
                  className="flex-1 bg-zinc-800 border border-zinc-700 rounded-lg px-2.5 py-1.5 text-xs text-zinc-200 focus:outline-none focus:border-red-500"
                >
                  {rcloneRemotes.map((rem) => (
                    <option key={rem} value={rem}>
                      {rem}:
                    </option>
                  ))}
                </select>
              </div>
            )}

            {/* Search Input */}
            <div className="flex space-x-2">
              <div className="relative flex-1">
                <Search className="absolute left-3 top-2.5 h-4 w-4 text-zinc-500" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key !== 'Enter') return;
                    if (transferMode === 'rclone' && !selectedRemote) {
                      setVideos([]);
                      return;
                    }
                    fetchVideos(
                      searchQuery,
                      false,
                      transferMode === 'rclone' ? 'rclone' : undefined,
                      transferMode === 'rclone' && selectedRemote ? selectedRemote : undefined
                    );
                  }}
                  placeholder="Filter videos in Google Drive..."
                  className="w-full bg-zinc-800 border border-zinc-700 rounded-lg pl-9 pr-3 py-2 text-xs text-zinc-200 focus:outline-none focus:border-red-500"
                />
              </div>
              <button
                type="button"
                onClick={() => {
                  if (transferMode === 'rclone' && !selectedRemote) {
                    setVideos([]);
                    return;
                  }
                  fetchVideos(
                    searchQuery,
                    false,
                    transferMode === 'rclone' ? 'rclone' : undefined,
                    transferMode === 'rclone' && selectedRemote ? selectedRemote : undefined
                  );
                }}
                disabled={loadingVideos}
                className="px-3 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-xs font-medium text-zinc-200"
              >
                Search
              </button>
            </div>

            {/* Videos List */}
            <div className="border border-zinc-800 rounded-lg max-h-[360px] overflow-y-auto divide-y divide-zinc-800/80 bg-zinc-950/40">
              {loadingVideos ? (
                <div className="flex items-center justify-center p-8 text-zinc-500 text-xs space-x-2">
                  <Loader2 className="h-4 w-4 animate-spin text-red-500" />
                  <span>Loading Google Drive videos...</span>
                </div>
              ) : videos.length === 0 ? (
                <div className="text-center p-8 text-xs text-zinc-500">
                  No videos found in Drive or search query returned empty.
                </div>
              ) : (
                videos.map((vid) => {
                  const isSelected = selectedVideo?.id === vid.id;
                  return (
                    <div
                      key={vid.id}
                      onClick={() => handleSelectVideo(vid)}
                      className={`p-3 cursor-pointer flex items-center justify-between transition-colors ${
                        isSelected ? 'bg-red-950/40 border-l-4 border-red-500' : 'hover:bg-zinc-800/50'
                      }`}
                    >
                      <div className="flex items-center space-x-3 min-w-0">
                        <FileVideo className={`h-5 w-5 shrink-0 ${isSelected ? 'text-red-400' : 'text-zinc-500'}`} />
                        <div className="min-w-0">
                          <p className="text-xs font-medium text-zinc-200 truncate">{vid.name}</p>
                          <p className="text-[11px] text-zinc-500 font-mono">
                            {vid.size_formatted} {vid.modified_time ? `• ${vid.modified_time}` : ''}
                          </p>
                        </div>
                      </div>

                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleSelectVideo(vid);
                        }}
                        className={`text-xs px-2.5 py-1 rounded font-medium ${
                          isSelected
                            ? 'bg-red-600 text-white'
                            : 'bg-zinc-800 text-zinc-300 hover:bg-zinc-700'
                        }`}
                      >
                        {isSelected ? 'Selected' : 'Select'}
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>

        {/* 3. Import & Export Action Panels */}
        <div className="lg:col-span-5 space-y-6">
          {/* Import Panel */}
          <form onSubmit={handleImport} className="bg-zinc-900 border border-zinc-800 rounded-xl p-5 space-y-4">
            <div className="flex items-center space-x-2 border-b border-zinc-800 pb-3">
              <Download className="h-5 w-5 text-red-400" />
              <div>
                <h3 className="text-sm font-semibold text-white">Import from Google Drive</h3>
                <p className="text-xs text-zinc-400">Link or download video directly to local project</p>
              </div>
            </div>

            {/* Transfer Method Selector */}
            {(canSymlink || canRclone || canOAuth) && (canRclone || (canSymlink && canOAuth)) && (
              <div className="space-y-1.5">
                <label htmlFor="gdrive-transfer-mode" className="block text-xs font-medium text-zinc-300">
                  Transfer Method
                </label>
                <select
                  id="gdrive-transfer-mode"
                  data-testid="gdrive-transfer-mode-select"
                  value={transferMode}
                  onChange={(e) => handleTransferModeChange(e.target.value as GDriveTransferMode)}
                  disabled={isTransferActive}
                  className="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-red-500"
                >
                  {canSymlink && <option value="symlink">Symlink (zero-copy)</option>}
                  {canRclone && <option value="rclone">Download locally via rclone</option>}
                  {canOAuth && !canSymlink && <option value="oauth">OAuth API download</option>}
                  {canOAuth && canSymlink && <option value="oauth">OAuth API download</option>}
                </select>
              </div>
            )}

            {/* Warning when rclone is installed without configured remotes */}
            {canRclone && rcloneRemotes.length === 0 && (
              <div
                data-testid="rclone-no-remotes-warning"
                className="flex items-start space-x-2 text-xs text-amber-300 bg-amber-950/40 border border-amber-800/60 p-3 rounded-lg"
              >
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                <span>
                  rclone is installed, but no remote is configured yet. Run{' '}
                  <code className="font-mono text-amber-200">rclone config</code> in Colab or use Symlink.
                </span>
              </div>
            )}

            {/* Disk Space Warning Banner */}
            {diskBanner && (
              <div
                data-testid="gdrive-disk-warning"
                className={`flex items-start space-x-2 text-xs p-3 rounded-lg border ${
                  diskBanner.level === 'red'
                    ? 'text-red-300 bg-red-950/40 border-red-800/60'
                    : 'text-amber-300 bg-amber-950/40 border-amber-800/60'
                }`}
              >
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                <span>{diskBanner.message}</span>
              </div>
            )}

            {/* Active rclone Transfer Progress Bar */}
            {isTransferActive && activeTransfer && (
              <div
                data-testid="gdrive-transfer-progress"
                className="space-y-2 bg-zinc-950/60 border border-zinc-700 p-3 rounded-lg text-xs"
              >
                <div className="flex items-center justify-between text-zinc-200">
                  <span className="font-medium truncate pr-2">
                    {activeTransfer.status === 'queued' ? 'Queued...' : `Downloading ${activeTransfer.filename}`}
                  </span>
                  <span className="font-mono text-sky-300">{activeTransfer.percent.toFixed(1)}%</span>
                </div>
                <div className="w-full h-2 bg-zinc-800 rounded-full overflow-hidden">
                  <div
                    className="h-full bg-sky-500 transition-all duration-300"
                    style={{ width: `${Math.min(100, Math.max(0, activeTransfer.percent))}%` }}
                  />
                </div>
                <div className="flex items-center justify-between text-[11px] text-zinc-400 font-mono">
                  <span>
                    {formatBytes(activeTransfer.bytes_transferred)}
                    {activeTransfer.total_bytes ? ` / ${formatBytes(activeTransfer.total_bytes)}` : ''}
                  </span>
                  <span>
                    {activeTransfer.speed ? activeTransfer.speed : ''}
                    {activeTransfer.eta ? ` • ETA ${activeTransfer.eta}` : ''}
                  </span>
                </div>
                <button
                  type="button"
                  data-testid="cancel-gdrive-transfer-button"
                  onClick={handleCancelTransfer}
                  disabled={isCancelling}
                  className="w-full flex items-center justify-center space-x-1.5 rounded-md bg-zinc-800 hover:bg-zinc-700 border border-zinc-600 px-3 py-1.5 text-xs font-medium text-red-300 transition-colors disabled:opacity-50"
                >
                  <XCircle className="h-3.5 w-3.5" />
                  <span>{isCancelling ? 'Cancelling...' : 'Cancel Transfer'}</span>
                </button>
              </div>
            )}

            {importError && (
              <div className="flex items-center space-x-2 text-xs text-red-400 bg-red-950/40 border border-red-800/60 p-3 rounded-lg">
                <AlertCircle className="h-4 w-4 shrink-0" />
                <span>{importError}</span>
              </div>
            )}

            {importResult && (
              <div className="space-y-2 bg-emerald-950/40 border border-emerald-800/60 p-3 rounded-lg text-xs text-emerald-300">
                <div className="flex items-center space-x-1.5 font-medium">
                  <CheckCircle2 className="h-4 w-4" />
                  <span>Imported Successfully</span>
                </div>
                <p className="font-mono text-[11px] text-zinc-300 truncate">
                  Path: {importResult.video_path}
                </p>
                {onSelectVideo && (
                  <button
                    type="button"
                    onClick={() => onSelectVideo(importResult.video_path, importResult.project_folder)}
                    className="flex items-center space-x-1 text-xs text-emerald-400 hover:text-emerald-300 font-semibold underline mt-1"
                  >
                    <span>Use in Generator Tab</span>
                    <ArrowRight className="h-3 w-3" />
                  </button>
                )}
              </div>
            )}

            <div className="space-y-1.5">
              <label htmlFor="gdrive-selected-file" className="block text-xs font-medium text-zinc-300">Selected File</label>
              <input
                id="gdrive-selected-file"
                type="text"
                readOnly
                value={selectedVideo ? `${selectedVideo.name} (${selectedVideo.size_formatted})` : ''}
                placeholder="Select a video from the picker on the left"
                className="w-full bg-zinc-950 border border-zinc-800 rounded-lg px-3 py-2 text-xs text-zinc-400 focus:outline-none"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="gdrive-import-project-name" className="block text-xs font-medium text-zinc-300">Target Project Folder</label>
              <input
                id="gdrive-import-project-name"
                type="text"
                value={importProjectName}
                onChange={(e) => setImportProjectName(e.target.value)}
                placeholder="e.g. DriveImport_01"
                className="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-red-500"
              />
            </div>

            <button
              type="submit"
              data-testid="import-gdrive-button"
              disabled={isImportDisabled}
              className="w-full flex items-center justify-center space-x-2 rounded-lg bg-red-600 hover:bg-red-500 text-white px-4 py-2 text-xs font-semibold transition-colors disabled:opacity-50"
            >
              {isImporting || isTransferActive ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>{isTransferActive ? 'Downloading Video...' : 'Importing Video...'}</span>
                </>
              ) : (
                <>
                  <Download className="h-4 w-4" />
                  <span>Import to Workspace</span>
                </>
              )}
            </button>
          </form>

          {/* Backup / Export Panel */}
          <form onSubmit={handleExport} className="bg-zinc-900 border border-zinc-800 rounded-xl p-5 space-y-4">
            <div className="flex items-center space-x-2 border-b border-zinc-800 pb-3">
              <Upload className="h-5 w-5 text-red-400" />
              <div>
                <h3 className="text-sm font-semibold text-white">Backup Project to Google Drive</h3>
                <p className="text-xs text-zinc-400">Export viral clips and data to Drive folder</p>
              </div>
            </div>

            {exportError && (
              <div className="flex items-center space-x-2 text-xs text-red-400 bg-red-950/40 border border-red-800/60 p-3 rounded-lg">
                <AlertCircle className="h-4 w-4 shrink-0" />
                <span>{exportError}</span>
              </div>
            )}

            {exportResult && (
              <div className="space-y-1 bg-emerald-950/40 border border-emerald-800/60 p-3 rounded-lg text-xs text-emerald-300">
                <div className="flex items-center space-x-1.5 font-medium">
                  <CheckCircle2 className="h-4 w-4" />
                  <span>Backup Export Completed</span>
                </div>
                <p className="font-mono text-[11px] text-zinc-300 truncate">
                  Destination: {exportResult.destination}
                </p>
              </div>
            )}

            <div className="space-y-1.5">
              <label htmlFor="gdrive-export-project-name" className="block text-xs font-medium text-zinc-300">Local Project Name</label>
              <input
                id="gdrive-export-project-name"
                type="text"
                value={exportProjectName}
                onChange={(e) => setExportProjectName(e.target.value)}
                placeholder="e.g. MyShortsProject"
                className="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-red-500"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="gdrive-destination-folder" className="block text-xs font-medium text-zinc-300">Destination Drive Folder</label>
              <input
                id="gdrive-destination-folder"
                type="text"
                value={destinationFolder}
                onChange={(e) => setDestinationFolder(e.target.value)}
                placeholder="ViralCutter_Backups"
                className="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-red-500"
              />
            </div>

            <button
              type="submit"
              data-testid="export-gdrive-button"
              disabled={isExporting || !exportProjectName.trim()}
              className="w-full flex items-center justify-center space-x-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 border border-zinc-700 px-4 py-2 text-xs font-semibold transition-colors disabled:opacity-50"
            >
              {isExporting ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin text-red-400" />
                  <span>Uploading to Drive...</span>
                </>
              ) : (
                <>
                  <FolderArchive className="h-4 w-4" />
                  <span>Backup to Drive</span>
                </>
              )}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
};

export default GDriveTab;
