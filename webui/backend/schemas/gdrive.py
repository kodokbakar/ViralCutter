from typing import List, Optional
from pydantic import BaseModel, Field


class GDriveStatusResponse(BaseModel):
    available: bool = Field(..., description="Whether Google Drive integration is available")
    mode: str = Field(..., description="Integration mode: colab_mount, oauth, rclone, or unconfigured")
    message: str = Field(..., description="Detailed status description or instruction")
    rclone_available: bool = Field(default=False, description="Whether rclone CLI is available")
    rclone_remotes: List[str] = Field(default_factory=list, description="Configured rclone remote names")
    available_modes: List[str] = Field(default_factory=list, description="All currently available modes")
    disk_free_bytes: Optional[int] = Field(default=None, description="Available disk space in bytes")
    disk_free_formatted: Optional[str] = Field(default=None, description="Human-readable free disk space")
    disk_total_bytes: Optional[int] = Field(default=None, description="Total disk space in bytes")


class GDriveVideoItem(BaseModel):
    id: str = Field(..., description="Drive file ID or relative path identifier")
    name: str = Field(..., description="Display file name")
    size: Optional[int] = Field(default=None, description="Size in bytes if known")
    size_formatted: str = Field(default="unknown size", description="Human-readable file size")
    modified_time: Optional[str] = Field(default=None, description="Last modification timestamp")
    path: Optional[str] = Field(default=None, description="Direct filesystem or remote relative path")
    remote: Optional[str] = Field(default=None, description="rclone remote name if source_mode is rclone")
    source_mode: Optional[str] = Field(default=None, description="Listing source mode: colab_mount, oauth, or rclone")


class GDriveImportRequest(BaseModel):
    file_id: Optional[str] = Field(default=None, description="Google Drive file ID for OAuth or rclone mode")
    file_path: Optional[str] = Field(default=None, description="Filesystem path if mounted via Colab")
    project_name: Optional[str] = Field(default=None, description="Optional target project folder name")
    transfer_mode: Optional[str] = Field(default=None, description="Transfer method: symlink, rclone, or oauth")
    remote: Optional[str] = Field(default=None, description="Configured rclone remote name")
    remote_path: Optional[str] = Field(default=None, description="Relative path within rclone remote")
    expected_size: Optional[int] = Field(default=None, ge=0, description="Expected file size in bytes")


class GDriveImportResponse(BaseModel):
    status: str = Field(default="imported", description="Import result status")
    video_path: str = Field(..., description="Local path to staged video")
    project_folder: str = Field(..., description="Target project folder path")
    transfer_id: Optional[str] = Field(default=None, description="Async transfer ID for rclone mode")
    mode: Optional[str] = Field(default=None, description="Transfer mode used for import")
    bytes_total: Optional[int] = Field(default=None, description="Expected total transfer bytes")
    disk_free_bytes: Optional[int] = Field(default=None, description="Free disk bytes measured before transfer")
    disk_warning: Optional[str] = Field(default=None, description="Warning if disk space is tight")


class GDriveTransferStatusResponse(BaseModel):
    transfer_id: str = Field(..., description="Unique transfer identifier")
    status: str = Field(..., description="Transfer state: queued, running, completed, failed, or cancelled")
    mode: str = Field(..., description="Transfer mode")
    remote: str = Field(..., description="Configured rclone remote name")
    remote_path: str = Field(..., description="Relative remote path")
    filename: str = Field(..., description="Destination filename")
    bytes_transferred: int = Field(default=0, description="Bytes downloaded so far")
    total_bytes: Optional[int] = Field(default=None, description="Total bytes if known")
    percent: float = Field(default=0.0, description="Completion percentage (0..100)")
    speed: Optional[str] = Field(default=None, description="Current transfer speed")
    eta: Optional[str] = Field(default=None, description="Estimated time remaining")
    video_path: Optional[str] = Field(default=None, description="Final local video path when completed")
    project_folder: Optional[str] = Field(default=None, description="Target project folder path")
    error: Optional[str] = Field(default=None, description="Error or cancellation message")
    started_at: str = Field(..., description="ISO timestamp when transfer was queued")
    ended_at: Optional[str] = Field(default=None, description="ISO timestamp when transfer finished")
    disk_warning: Optional[str] = Field(default=None, description="Pre-flight disk space warning if any")


class GDriveTransferCancelResponse(BaseModel):
    transfer_id: str = Field(..., description="Unique transfer identifier")
    status: str = Field(..., description="Current transfer status after cancel request")
    message: str = Field(..., description="Outcome message")


class GDriveExportRequest(BaseModel):
    project_name: str = Field(..., description="Project name to export to Drive")
    destination_folder: Optional[str] = Field(default=None, description="Drive destination folder path")


class GDriveExportResponse(BaseModel):
    status: str = Field(default="exported", description="Export status")
    destination: str = Field(..., description="Drive destination path where export was copied")
