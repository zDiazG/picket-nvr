import type { components } from './schema.d.ts';

type S = components['schemas'];

export type ApiError = S['Error'];
export type SessionInfo = S['SessionInfo'];
export type Me = S['Me'];
export type Camera = S['Camera'];
export type CameraState = S['CameraState'];
export type BuiltInTheme = S['BuiltInTheme'];
export type CameraPage = S['CameraPage'];
export type CoveragePage = S['CoveragePage'];
export type Interval = S['Interval'];
export type LiveSessionRequest = S['LiveSessionRequest'];

/** SD has MSE and HLS paths; HD is an MSE stream and is unavailable without MSE support. */
export type LiveSession = S['LiveSession'];
/** H2/H3 serves HD over MSE only, so the upgrade response has no HD HLS playlist. */
export type LiveUpgrade = Omit<S['LiveUpgrade'], 'hd_playlist_path'> & { hd_playlist_path: string | null };
export type LiveSettings = S['LiveSettings'];
export type LivePools = S['LivePools'];
export type LivePool = LivePools['pools'][number];
export type LiveProfilePreference = LiveSessionRequest['profile_preference'];
export type LiveUnavailableReason = S['LiveUnavailableReason'];
export type LiveDegradedReason = S['LiveDegradedReason'];

export type SetupState = S['SetupState'];
export type SetupAdmin = S['SetupAdmin'];
export type SignUpRequest = S['SignUpRequest'];
export type Registration = S['Registration'];
export type RegistrationSetting = S['RegistrationSetting'];
export type UserStatus = S['UserStatus'];
export type UserCreate = S['UserCreate'];
export type UserPatch = S['UserPatch'];
export type UserApproval = S['UserApproval'];
export type GrantSet = S['GrantSet'];
export type GrantPage = S['GrantPage'];
export type Grant = GrantSet['grants'][number];

export type Role = S['Role'];
export type GrantAction = S['GrantAction'];
export type HubEvent = S['Event'];
export type EventPage = S['EventPage'];
export type Severity = S['Severity'];
export type ExportJob = S['ExportJob'];
export type ExportList = S['ExportList'];
export type User = S['User'];
export type UserPage = S['UserPage'];
export type HubNode = S['Node'];
export type HealthOverview = S['HealthOverview'];
export type About = S['About'];
export type Appearance = S['Appearance'];
export type AppearanceWrite = S['AppearanceWrite'];
export type CaptureDefaults = S['CaptureDefaults'];
export type UserSettings = S['UserSettings'];
export type Motion = S['Motion'];
export type MotionOverride = S['MotionOverride'];
export type UserNotifySettings = S['UserNotifySettings'];
export type UserNotifySettingsWrite = S['UserNotifySettingsWrite'];
export type NotifyCategories = S['NotifyCategories'];
export type CameraProbeRequest = S['CameraProbeRequest'];
/** One open port of the discovery answer (storage 0.9.0, unreleased; the schema is not regenerated yet). */
export interface CameraDiscoveredPort {
  port: number;
  protocol: 'rtsp' | 'onvif' | 'http' | 'https' | 'unknown';
  function: string;
  detail: string;
}
/** The open ports of one host. `onvif_port` is the first port that answered ONVIF, or null. */
export interface CameraDiscovery {
  address: string | null;
  onvif_port: number | null;
  ports: CameraDiscoveredPort[];
}
export type CameraDiscoveryRequest = { address: string; node_id?: string };
/** A probe carries `discovery` when the address was a bare host; null for host:port. */
export type CameraProbeResult = S['CameraProbeResult'] & { discovery?: CameraDiscovery | null };
export type CameraConnection = S['CameraConnection'];
export type CameraCreate = S['CameraCreate'];
export type CameraPatch = S['CameraPatch'];
export type CameraCredentials = S['CameraCredentials'];
export type CameraApplyResult = S['CameraApplyResult'];
export type CameraTestRequest = S['CameraTestRequest'];
export type CameraTestResult = S['CameraTestResult'];
export type StorageProfile = S['StorageProfile'];
export type PtzCommand = S['PtzCommand'];
export type PtzControlLease = S['PtzControlLease'];
export type CaptureSession = S['CaptureSession'];
export type CaptureRequest = S['CaptureRequest'];
export type PtzPreset = S['PtzPreset'];
export type PtzPresetCreate = S['PtzPresetCreate'];
export type NodeClip = S['ClipItem'];
export type NodeClipPage = S['ClipPage'];
export type PtzResult = S['PtzResult'];
export type EventSource = S['EventSource'];
export type MotionPage = S['MotionPage'];
export interface ServiceHealth {
  ready: boolean;
}
