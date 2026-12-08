export interface SetupStep {
  label: string;
  url?: string;
  urlLabel?: string;
  /** Show this server's OAuth redirect URI (`OAuthSetupInfo.redirect_uri`)
   *  under the step, for the user to register with the provider. */
  redirectUri?: boolean;
}

/** The section of the Connectors tab a connector is listed in. */
export type ConnectorGroup = 'google' | 'apple' | 'external';

export interface ConnectorMeta {
  connector_id: string;
  display_name: string;
  auth_type: 'oauth' | 'local' | 'bridge' | 'filesystem' | 'token';
  /** The Connectors tab section; see `connectorGroup`. */
  group: ConnectorGroup;
  icon: string;
  description: string;
  unitLabel?: string;  // "emails", "messages", "meeting notes", "pages", "notes", etc.
  steps?: SetupStep[];
  troubleshooting?: string[];
  inputFields?: Array<{
    name: string;
    placeholder: string;
    type?: 'text' | 'password' | 'number' | 'select';
    required?: boolean;
    defaultValue?: string;
    options?: Array<{ value: string; label: string }>;
  }>;
}

export interface OAuthSetupInfo {
  provider: string;
  setup_url: string;
  /** The provider's one-line setup hint. It can describe the CLI flow; see
   *  `OAUTH_SERVER_FLOW_HINTS`. */
  setup_hint: string;
  /** This server's OAuth callback for the provider,
   *  `/v1/connectors/oauth/{provider}/callback`: the redirect URI that
   *  `/oauth/start` sends to the provider, the same for every Google card. */
  redirect_uri: string;
  has_credentials: boolean;
}

/** A live tool that agents get while its connector is connected. */
export interface ConnectorTool {
  name: string;
  description: string;
  /** True when the tool changes data in the service (create, update,
   *  complete); false when it only reads. */
  writes: boolean;
}

/** A connector from `GET /v1/connectors` or `GET /v1/connectors/{id}`. */
export interface ConnectorInfo {
  connector_id: string;
  display_name: string;
  auth_type: "oauth" | "local" | "bridge" | "filesystem" | "token";
  connected: boolean;
  /** False for a tools-only connector, such as Google Docs: it indexes
   *  nothing, so the UI never calls its sync endpoints. */
  syncs: boolean;
  auth_url?: string;
  /** Only `GET /v1/connectors/{id}` lists them, and only while connected. */
  tools?: ConnectorTool[];
  chunks?: number;
  oauth_setup?: OAuthSetupInfo | null;
}

export interface SyncStatus {
  state: "idle" | "syncing" | "stopping" | "paused" | "error";
  items_synced: number;
  items_total: number;
  /** Items processed in the current (or most recent) run only. `null`
   *  when no sync has been triggered through this server session yet. */
  new_items_synced?: number | null;
  /** ISO 8601 timestamp of the oldest indexed item, used to label how far
   *  back the corpus reaches ("past 3 months", "past 5 years"). `null`
   *  before anything is indexed. */
  oldest_item_date?: string | null;
  last_sync: string | null;
  error: string | null;
}

/** Response from POST /v1/connectors/{id}/sync. The sync runs in the
 *  background; GET /v1/connectors/{id}/sync reports its progress. */
export interface TriggerSyncResponse {
  connector_id: string;
  status: 'started' | 'already_syncing' | 'cancelled';
}

export interface ConnectRequest {
  path?: string;
  token?: string;
  code?: string;
  email?: string;
  password?: string;
  /** Non-secret connector configuration such as a weather location or RSS feeds. */
  config?: Record<string, unknown>;
  host?: string;
  port?: number;
  security?: 'tls' | 'starttls';
}

/** Response from POST /v1/connectors/{id}/connect.
 *  For OAuth connectors, pasting a Client ID / Secret pair only registers the
 *  app credentials; the backend returns `status: "oauth_required"` plus an
 *  `oauth_start` path. The UI POSTs to it for the provider's consent URL
 *  (which carries a single-use `state`) and opens that URL to run the browser
 *  consent flow that actually mints an access token (see issue #512). */
export interface ConnectResponse {
  connector_id: string;
  connected: boolean;
  status: "connected" | "pending" | "oauth_required" | "disconnected";
  oauth_start?: string;
  sync_status?: string | null;
}

/** Setup text, keyed by OAuth provider, for providers whose server hint
 *  (`OAuthSetupInfo.setup_hint`) names the CLI's redirect URI. The UI runs
 *  the server flow, so it shows `OAuthSetupInfo.redirect_uri` after the text. */
export const OAUTH_SERVER_FLOW_HINTS: Partial<Record<string, string>> = {
  spotify: 'Create an app and add this redirect URI to it:',
};

/** Setup steps of every Google card. One Google sign-in connects every
 *  Google connector: the server stores the token for each of them. Gmail,
 *  Drive, Calendar, Docs, Sheets, Slides, Chat and Tasks go through Google's
 *  remote MCP servers, which need each product's MCP API enabled and refuse
 *  tokens from an OAuth client that is not marked for AI agents. Contacts
 *  reads the People API. */
const GOOGLE_OAUTH_STEPS: SetupStep[] = [
  {
    label: 'Create a Google Cloud project, or select an existing one.',
    url: 'https://console.cloud.google.com/projectcreate',
    urlLabel: 'Create Project',
  },
  {
    label: 'Enable these APIs in that project: Gmail API, Gmail MCP API, Google Drive API, Drive MCP API, Google Calendar API, Calendar MCP API, Google Docs API, Docs MCP API, Google Sheets API, Sheets MCP API, Google Slides API, Slides MCP API, Google Chat API, Chat MCP API, Tasks MCP API and People API. ALP reaches every Google product except Contacts through Google’s MCP servers, which need the product’s MCP API.',
    url: 'https://console.cloud.google.com/apis/library',
    urlLabel: 'Open API Library',
  },
  {
    label: 'Create an OAuth client ID with application type "Web application". Under "Authorized redirect URIs" add the redirect URI below, select "Use this client for an AI-powered agent" (Google’s MCP servers refuse tokens from other clients), then click "Create".',
    url: 'https://console.cloud.google.com/apis/credentials',
    urlLabel: 'Open Credentials',
    redirectUri: true,
  },
  {
    label: 'Paste the Client ID and Client Secret below and click Connect, then approve access on the Google sign-in page. One sign-in connects Gmail, Google Drive, Google Calendar, Google Contacts, Google Tasks, Google Chat, Google Docs, Google Sheets and Google Slides.',
  },
];

/** Troubleshooting tips of every Google card. */
const GOOGLE_OAUTH_TROUBLESHOOTING: string[] = [
  'Sync fails with HTTP 401 right after you sign in? Select "Use this client for an AI-powered agent" on the OAuth client. If Google won’t let you change it, create a new Web application client with it selected and connect with its Client ID and secret. Then disconnect and connect again.',
  'Sync fails with HTTP 403? Check that the product API and its MCP API are both enabled in the project that owns the OAuth client.',
  'A Google connector stopped working after an ALP update? The update may need new Google permissions. Disconnect your Google connectors, then connect again and approve the new access.',
];

/** The OAuth client fields of every Google card. */
const GOOGLE_OAUTH_FIELDS: NonNullable<ConnectorMeta['inputFields']> = [
  { name: 'email', placeholder: 'Client ID (e.g. 123456-abc.apps.googleusercontent.com)', type: 'text' },
  { name: 'password', placeholder: 'Client Secret', type: 'password' },
];

/** A Google card: it signs in with the shared Google OAuth client. */
function googleConnector(
  connector_id: string,
  display_name: string,
  icon: string,
  description: string,
  unitLabel?: string,
): ConnectorMeta {
  return {
    connector_id,
    display_name,
    auth_type: 'oauth',
    group: 'google',
    icon,
    description,
    ...(unitLabel ? { unitLabel } : {}),
    steps: GOOGLE_OAUTH_STEPS,
    troubleshooting: GOOGLE_OAUTH_TROUBLESHOOTING,
    inputFields: GOOGLE_OAUTH_FIELDS,
  };
}

/** The steps of every Apple card that reads a macOS database: give the app
 *  that runs ALP Full Disk Access, then click Connect. A local connector
 *  is connected only after that click (the server stores the opt-in). */
const FULL_DISK_ACCESS_STEPS: SetupStep[] = [
  {
    label: 'Open the Apple menu () → System Settings → Privacy & Security (in the left sidebar) → scroll down and click "Full Disk Access"',
  },
  {
    label: 'Click the "+" button at the bottom of the list. Navigate to Applications → Utilities → select "Terminal.app" (or iTerm2/Warp if you use those). If you\'re using the desktop app, also add "ALP.app" from Applications',
  },
  {
    label: 'Toggle the switch ON next to each app you added. Close and reopen your terminal (or restart ALP), then click Connect.',
  },
];

export const SOURCE_CATALOG: ConnectorMeta[] = [
  // ── Google ─────────────────────────────────────────────────────────
  {
    // Unified Gmail card. Defaults to the IMAP (app-password) flow because
    // it needs no Google Cloud setup; the OAuth path is offered as an
    // "Advanced" disclosure rendered in ConnectorsPage.
    connector_id: 'gmail_imap',
    display_name: 'Gmail',
    auth_type: 'oauth',
    group: 'google',
    icon: 'Mail',
    description: 'Email messages and threads',
    unitLabel: 'emails',
    steps: [
      {
        label: 'Make sure 2-Step Verification is enabled, then generate a 16-character App Password (Mail / Other / "ALP"). Paste it below \u2014 spaces are fine, and use the app password, not your regular Gmail password.',
        url: 'https://myaccount.google.com/apppasswords',
        urlLabel: 'How to get an app password \u2192',
      },
    ],
    troubleshooting: [
      "Don't see App Passwords? Make sure 2-Step Verification is enabled first.",
      "Google Workspace user? Your admin may need to enable App Passwords for your organization.",
    ],
    inputFields: [
      { name: 'email', placeholder: 'you@gmail.com', type: 'text' },
      { name: 'password', placeholder: 'App password (xxxx xxxx xxxx xxxx)', type: 'password' },
    ],
  },
  googleConnector('gdrive', 'Google Drive', 'FolderOpen', 'Docs, Sheets, Slides, PDFs and Office files', 'files'),
  googleConnector('gcalendar', 'Google Calendar', 'Calendar', 'Events and meetings', 'events'),
  googleConnector('gcontacts', 'Google Contacts', 'Users', 'People and contact info', 'contacts'),
  googleConnector('google_tasks', 'Google Tasks', 'ListChecks', 'Tasks and to-dos', 'tasks'),
  googleConnector('gchat', 'Google Chat', 'MessagesSquare', 'Search and read your Chat spaces, group chats and direct messages', 'messages'),
  // Agents work on these files through their tools. Whether a connector
  // also indexes is the server's `syncs` flag, not the catalog's.
  googleConnector('gdocs', 'Google Docs', 'FileText', 'Let agents read and edit your Docs'),
  googleConnector('gsheets', 'Google Sheets', 'FileSpreadsheet', 'Let agents read and update your spreadsheets'),
  googleConnector('gslides', 'Google Slides', 'Presentation', 'Let agents read and edit your presentations'),
  // ── Apple ──────────────────────────────────────────────────────────
  {
    connector_id: 'apple_notes',
    display_name: 'Apple Notes',
    auth_type: 'local',
    group: 'apple',
    icon: 'FileText',
    description: 'macOS Notes app',
    unitLabel: 'notes',
    steps: [
      ...FULL_DISK_ACCESS_STEPS,
      {
        label: 'The first time an agent creates a note, macOS asks whether ALP may control Notes: click Allow. To change this later, open System Settings → Privacy & Security → Automation.',
      },
    ],
  },
  {
    connector_id: 'apple_calendar',
    display_name: 'Apple Calendar',
    auth_type: 'local',
    group: 'apple',
    icon: 'Calendar',
    description: 'macOS Calendar events, from yesterday to a week ahead',
    unitLabel: 'events',
    steps: [
      ...FULL_DISK_ACCESS_STEPS,
      {
        label: 'The first time an agent creates an event, macOS asks whether ALP may control Calendar: click Allow. To change this later, open System Settings → Privacy & Security → Automation.',
      },
    ],
  },
  {
    connector_id: 'apple_contacts',
    display_name: 'Apple Contacts',
    auth_type: 'local',
    group: 'apple',
    icon: 'Users',
    description: 'macOS Contacts app',
    unitLabel: 'contacts',
    steps: FULL_DISK_ACCESS_STEPS,
  },
  {
    connector_id: 'imessage',
    display_name: 'iMessage',
    auth_type: 'local',
    group: 'apple',
    icon: 'MessageSquare',
    description: 'macOS Messages history',
    unitLabel: 'messages',
    steps: FULL_DISK_ACCESS_STEPS,
  },
  {
    connector_id: 'apple_reminders',
    display_name: 'Apple Reminders',
    auth_type: 'local',
    group: 'apple',
    icon: 'ListTodo',
    description: 'Your reminders and lists from the Reminders app. Agents can add, change and complete reminders.',
    unitLabel: 'reminders',
    // ALP reads Reminders through Automation, so it needs no Full Disk
    // Access, and the first sync already asks for Automation.
    steps: [
      { label: 'Open Reminders once so your lists are on this Mac.' },
      {
        label: 'Click Connect. When macOS asks whether ALP may control Reminders, click Allow. To change this later, open System Settings → Privacy & Security → Automation.',
      },
    ],
  },
  {
    connector_id: 'apple_mail',
    display_name: 'Apple Mail',
    auth_type: 'local',
    group: 'apple',
    icon: 'Mail',
    description: 'Inbox and Sent mail from every account in the Mail app. Agents can search, read, mark and write drafts, and never send.',
    unitLabel: 'emails',
    // ALP reads Mail through Automation and needs no Full Disk Access.
    steps: [
      { label: 'Add your accounts in Mail and let it download your mail.' },
      { label: 'Click Connect. The first sync reads the last 90 days.' },
      {
        label: 'When macOS asks whether ALP may control Mail, click Allow (System Settings → Privacy & Security → Automation).',
      },
      { label: 'Drafts that agents write wait in your Drafts mailbox. You send them yourself.' },
    ],
  },
  {
    connector_id: 'icloud_drive',
    display_name: 'iCloud Drive',
    auth_type: 'local',
    group: 'apple',
    icon: 'Cloud',
    description: 'Text, Markdown, CSV, PDF and Word files in your iCloud Drive. Agents can browse, read and write text files.',
    unitLabel: 'files',
    // iCloud Drive needs no Full Disk Access: macOS asks for the folder.
    steps: [
      { label: 'Turn on iCloud Drive in System Settings → Apple Account → iCloud.' },
      {
        label: 'ALP reads only files that are on this Mac. To include a file that is only in iCloud, choose Download Now in Finder.',
      },
      { label: 'Click Connect. If macOS asks whether ALP may access iCloud Drive, click Allow.' },
    ],
  },
  {
    // The connector asks the Music app for its library through Automation;
    // it needs no Full Disk Access.
    connector_id: 'apple_music',
    display_name: 'Apple Music',
    auth_type: 'local',
    group: 'apple',
    icon: 'Music',
    description: 'macOS Music library',
    unitLabel: 'tracks',
    steps: [
      {
        label: 'Click Connect. When macOS asks whether ALP may control Music, click Allow. To change this later, open System Settings → Privacy & Security → Automation.',
      },
    ],
  },
  {
    // No steps: the card offers a Connect button (GenericConnectPanel). The
    // connector reads HealthKit or an exported Health archive on this Mac.
    connector_id: 'apple_health',
    display_name: 'Apple Health',
    auth_type: 'local',
    group: 'apple',
    icon: 'HeartPulse',
    description: 'Steps, sleep and heart rate from Apple Health',
    unitLabel: 'records',
  },
  // ── External ───────────────────────────────────────────────────────
  {
    connector_id: 'imap',
    display_name: 'Email (IMAP)',
    auth_type: 'oauth',
    group: 'external',
    icon: 'Mail',
    description: 'Any IMAP mailbox',
    unitLabel: 'emails',
    steps: [
      {
        label: 'Generate an app password with your email provider (IMAP must be enabled), then enter your email address and app password. Known providers are detected automatically; use the optional server settings for other providers.',
      },
    ],
    troubleshooting: [
      'Most providers require an app password rather than your normal password.',
      'Use TLS for implicit TLS (usually port 993), or STARTTLS (usually port 143).',
      'For security, private, loopback, link-local, and otherwise non-public server addresses are rejected.',
    ],
    inputFields: [
      { name: 'email', placeholder: 'you@example.com', type: 'text' },
      { name: 'password', placeholder: 'App password', type: 'password' },
      {
        name: 'host',
        placeholder: 'IMAP host (optional; auto-detected)',
        type: 'text',
        required: false,
      },
      {
        name: 'port',
        placeholder: 'Port (optional; 993 or 143)',
        type: 'number',
        required: false,
      },
      {
        name: 'security',
        placeholder: 'Connection security',
        type: 'select',
        defaultValue: 'tls',
        options: [
          { value: 'tls', label: 'TLS (usually port 993)' },
          { value: 'starttls', label: 'STARTTLS (usually port 143)' },
        ],
      },
    ],
  },
  {
    // Signs in with Microsoft (OAuth, delegated Mail.ReadWrite) and reads the
    // inbox through Microsoft Graph. Its agent tools draft, flag and move
    // mail but never send it. See src/alp/connectors/outlook.py.
    connector_id: 'outlook',
    display_name: 'Outlook',
    auth_type: 'oauth',
    group: 'external',
    icon: 'Mail',
    description: 'Outlook.com and Microsoft 365 email',
    unitLabel: 'emails',
    steps: [
      {
        label: 'Go to the Azure Portal → App Registrations → click "+ New registration". Name it "ALP", select "Accounts in any organizational directory and personal Microsoft accounts", and click Register',
        url: 'https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade',
        urlLabel: 'Open Azure App Registrations',
      },
      {
        label: 'In the left sidebar, click "Authentication" → "Add a platform" → "Web" and add the redirect URI below. The portal refuses http://127.0.0.1 addresses: for one of those, open "Manifest" and add it to "replyUrlsWithType" instead',
        redirectUri: true,
      },
      {
        label: 'In the left sidebar, click "API Permissions" → "Add a permission" → "Microsoft Graph" → "Delegated permissions" → search and check "Mail.ReadWrite" → click "Add permissions". Agents use it to draft, flag and move mail, never to send it',
      },
      {
        label: 'In the left sidebar, click "Certificates & secrets" → "New client secret" → set a description and expiry → click "Add" → immediately copy the "Value" (you won\'t see it again)',
      },
      {
        label: 'Go to "Overview" in the left sidebar and copy the "Application (client) ID". Paste both the Client ID and the Client Secret below',
      },
    ],
    troubleshooting: [
      'Microsoft says the redirect URI doesn’t match: add the exact address from step 2 to the app registration, under "Web".',
      'Microsoft says the app isn’t set up for your account type: under "Authentication", set "Supported account types" to include personal Microsoft accounts.',
      'Microsoft asks for admin approval: your organization lets only administrators allow "Mail.ReadWrite". Ask your IT administrator to grant consent for the app.',
      'Sync asks you to reconnect: the client secret may have expired. Create a new one, then disconnect Outlook and connect it again.',
    ],
    inputFields: [
      { name: 'email', placeholder: 'Application (client) ID', type: 'text' },
      { name: 'password', placeholder: 'Client Secret Value', type: 'password' },
    ],
  },
  {
    connector_id: 'slack',
    display_name: 'Slack',
    auth_type: 'oauth',
    group: 'external',
    icon: 'Hash',
    description: 'Read messages from every channel, private channel, DM, and group DM you have access to',
    unitLabel: 'messages',
    steps: [
      {
        label: 'Go to api.slack.com/apps and click "Create New App" → choose "From scratch". Name it "ALP" and pick your workspace',
        url: 'https://api.slack.com/apps',
        urlLabel: 'Open Slack Apps',
      },
      {
        label: 'In the left sidebar, click "OAuth & Permissions". Scroll down to "User Token Scopes" (NOT "Bot Token Scopes"). Click "Add an OAuth Scope" and add EACH of these scopes one by one:',
      },
      {
        label: 'channels:history • channels:read • groups:history • groups:read • im:history • im:read • mpim:history • mpim:read • users:read',
      },
      {
        label: 'In the left sidebar, click "Install App" → click "Install to Workspace" → click "Allow". After installing, copy the "User OAuth Token" that appears (starts with xoxp-, NOT xoxb-)',
      },
      {
        label: 'Paste the user token below. Sync indexes every channel, private channel, DM, and group DM you have access to — no need to invite anything to channels',
      },
      {
        label: '(Optional) Set the app icon: in the left sidebar click "Basic Information" → scroll to "Display Information" → upload the ALP logo',
        url: 'https://github.com/devsolux/alp/blob/main/assets/alp-slack-icon.jpg',
        urlLabel: 'Download icon',
      },
    ],
    inputFields: [
      { name: 'token', placeholder: 'xoxp-...', type: 'password' },
    ],
  },
  {
    connector_id: 'notion',
    display_name: 'Notion',
    auth_type: 'oauth',
    group: 'external',
    icon: 'FileText',
    description: 'Pages and databases',
    unitLabel: 'pages',
    steps: [
      {
        label: 'Go to notion.so/profile/integrations → click "+ New integration". Name it "ALP", select your workspace, and click Submit',
        url: 'https://www.notion.so/profile/integrations',
        urlLabel: 'Open Notion Integrations',
      },
      {
        label: 'Copy the "Internal Integration Secret" (starts with ntn_) and paste it below',
      },
      {
        label: 'To share ALL your pages at once: open any top-level page → click "..." (top right) → "Connections" → "Add connections" → search "ALP" → click it. This shares the page and all its sub-pages. Repeat for each top-level page, or share your entire workspace by doing this on every root page',
      },
      {
        label: 'Tip: if you have a single top-level page that contains everything, sharing just that one page will share all nested sub-pages automatically',
      },
    ],
    inputFields: [
      { name: 'token', placeholder: 'ntn_...', type: 'password' },
    ],
  },
  {
    connector_id: 'granola',
    display_name: 'Granola',
    auth_type: 'oauth',
    group: 'external',
    icon: 'Mic',
    description: 'AI meeting notes',
    unitLabel: 'meeting notes',
    steps: [
      { label: 'Open the Granola desktop app. Click the gear icon (Settings) in the bottom-left corner, then click "API"' },
      { label: 'Click "Generate API Key" (or copy your existing key). Paste the key below' },
    ],
    inputFields: [
      { name: 'token', placeholder: 'grn_...', type: 'password' },
    ],
  },
  {
    connector_id: 'obsidian',
    display_name: 'Obsidian',
    auth_type: 'filesystem',
    group: 'external',
    icon: 'FolderOpen',
    description: 'Markdown vault',
    unitLabel: 'notes',
    steps: [
      {
        label: 'Find your vault path: open Obsidian → click the vault name in the bottom-left corner → "Manage Vaults" → look at the path shown under your vault name. On macOS this is usually ~/Documents/MyVault or ~/Library/Mobile Documents/iCloud~md~obsidian/Documents/MyVault',
      },
      {
        label: 'Alternatively, open your vault folder in Finder (it contains a hidden .obsidian folder). Control-click the folder, hold down Option and choose "Copy … as Pathname" to get the full path',
      },
      {
        label: 'Paste the full path below. ALP indexes the .md, .markdown and .txt files in the vault and skips hidden folders such as .obsidian and .trash',
      },
    ],
    inputFields: [
      { name: 'path', placeholder: '/Users/you/Documents/MyVault', type: 'text' },
    ],
  },
  {
    connector_id: 'dropbox',
    display_name: 'Dropbox',
    auth_type: 'oauth',
    group: 'external',
    icon: 'FolderOpen',
    description: 'Cloud file storage',
    unitLabel: 'files',
    steps: [
      {
        label: 'Go to the Dropbox App Console and click "Create app". Choose "Scoped access" → "Full Dropbox" → give it a name (e.g. "ALP") → click "Create app"',
        url: 'https://www.dropbox.com/developers/apps/create',
        urlLabel: 'Open Dropbox App Console',
      },
      {
        label: 'Click the "Permissions" tab at the top. Check "files.metadata.read" and "files.content.read". Check "files.content.write" too only if agents may save files or create folders. Then click "Submit" at the bottom to save',
      },
      {
        label: 'Go back to the "Settings" tab. Under "OAuth 2", find "Generated access token" and click "Generate". Copy the token and paste it below',
      },
    ],
    inputFields: [
      { name: 'token', placeholder: 'Access token (sl.u...)', type: 'password' },
    ],
  },
  {
    // Reads chat exports from a folder on this device; it does not use the
    // WhatsApp Business (Meta Cloud) API. See src/alp/connectors/whatsapp.py.
    connector_id: 'whatsapp',
    display_name: 'WhatsApp',
    auth_type: 'filesystem',
    group: 'external',
    icon: 'MessageSquare',
    description: 'Exported WhatsApp chats',
    unitLabel: 'chats',
    steps: [
      {
        label: 'In WhatsApp, open a chat and choose Export chat from its menu, without media. Repeat for each chat you want ALP to index',
      },
      {
        label: 'Put the exported .txt files together in one folder on this computer. Unzip any .zip export first, and name each file after its chat: ALP uses the file name as the chat title',
      },
      {
        label: 'Paste the full path of that folder below. ALP indexes every .txt file directly inside it, one chat per file',
      },
    ],
    troubleshooting: [
      'ALP reads Android and iPhone exports with a 12- or 24-hour clock and dates written with /, . or -, such as "1/15/24, 10:30 AM - Alice: Hi", "15.01.24, 10:30 - Alice: Hi" or "[15/01/2024, 10:30:00] Alice: Hi". A chat whose message lines don’t start with a date and time like these is not indexed.',
      'ALP needs at least one .txt export in the folder before it can connect.',
    ],
    inputFields: [
      { name: 'path', placeholder: '/Users/you/Documents/WhatsApp', type: 'text' },
    ],
  },
  // The digest sources. GitHub, Oura and Weather check the key with the
  // service before the server saves it.
  {
    connector_id: 'github_notifications',
    display_name: 'GitHub Notifications',
    auth_type: 'token',
    group: 'external',
    icon: 'Bell',
    description: 'Notifications from your GitHub repositories',
    steps: [
      {
        label: 'Create a personal access token (classic) with the notifications scope. GitHub’s notifications API does not accept fine-grained tokens.',
        url: 'https://github.com/settings/tokens/new?scopes=notifications&description=ALP',
        urlLabel: 'Create Token',
      },
      { label: 'Paste the token below and click Connect. ALP checks it with GitHub before saving it.' },
    ],
    troubleshooting: [
      'Connect fails with HTTP 401 or 403? Use a personal access token (classic) with the notifications or repo scope. GitHub refuses fine-grained tokens for notifications.',
    ],
    inputFields: [{ name: 'token', placeholder: 'ghp_...', type: 'password' }],
  },
  {
    connector_id: 'hackernews',
    display_name: 'Hacker News',
    auth_type: 'local',
    group: 'external',
    icon: 'Newspaper',
    description: 'Top stories and their comments',
    // No fields: the card's Connect button stores the opt-in.
    steps: [
      { label: 'Hacker News needs no account. Click Connect to turn it on: ALP indexes the top stories, and agents can read the story lists and a story’s comments.' },
    ],
  },
  // No steps: the generic panel asks for the feed URLs.
  {
    connector_id: 'news_rss',
    display_name: 'News / RSS',
    auth_type: 'local',
    group: 'external',
    icon: 'Rss',
    description: 'Headlines from the RSS and Atom feeds you follow',
  },
  {
    connector_id: 'oura',
    display_name: 'Oura Ring',
    auth_type: 'token',
    group: 'external',
    icon: 'Moon',
    description: 'Daily sleep, readiness and activity',
    steps: [
      {
        label: 'Sign in to Oura on the web and create a personal access token.',
        url: 'https://cloud.ouraring.com/personal-access-tokens',
        urlLabel: 'Open Personal Access Tokens',
      },
      { label: 'Paste the token below and click Connect. ALP checks it with Oura before saving it.' },
    ],
    troubleshooting: [
      'Sync fails with HTTP 401? The token has expired or was revoked. Create a new one, then disconnect Oura Ring and connect it with the new token.',
    ],
    inputFields: [{ name: 'token', placeholder: 'Personal access token', type: 'password' }],
  },
  // Spotify and Strava have no steps: the generic panel shows the provider's
  // setup notice with this server's redirect URI, and goes straight to the
  // sign-in when the app credentials are already configured.
  {
    connector_id: 'spotify',
    display_name: 'Spotify',
    auth_type: 'oauth',
    group: 'external',
    icon: 'Music',
    description: 'Your recently played tracks',
  },
  {
    connector_id: 'strava',
    display_name: 'Strava',
    auth_type: 'oauth',
    group: 'external',
    icon: 'Bike',
    description: 'Your recent activities and workouts',
  },
  {
    connector_id: 'weather',
    display_name: 'Weather',
    auth_type: 'token',
    group: 'external',
    icon: 'CloudSun',
    description: 'Current conditions and the forecast for your location',
    steps: [
      {
        label: 'Create a free OpenWeather account and copy an API key. A new key can take up to two hours to start working.',
        url: 'https://home.openweathermap.org/api_keys',
        urlLabel: 'Open API Keys',
      },
      { label: 'Paste the key below, enter your city and country code, and click Connect. ALP checks the key with OpenWeather before saving it.' },
    ],
    troubleshooting: [
      'Connect fails right after you created the key? OpenWeather can take up to two hours to activate a new key. Try again later.',
      'Weather for the wrong place? Add the state and country code, for example Palo Alto,CA,US.',
    ],
    inputFields: [
      { name: 'token', placeholder: 'OpenWeather API key', type: 'password' },
      { name: 'location', placeholder: 'City, country (for example: Boston,US)', type: 'text' },
    ],
  },
  {
    connector_id: 'upload',
    display_name: 'Upload / Paste',
    auth_type: 'filesystem',
    group: 'external',
    icon: 'FileUp',
    description: 'Paste text or upload documents',
    unitLabel: 'documents',
    steps: [
      { label: 'Paste text or upload files (.txt, .md, .pdf, .docx, .csv) to add them to your knowledge base.' },
    ],
    inputFields: [],
  },
];

/** The Connectors tab section of a connector. The Gmail OAuth connector
 *  (`gmail`) shares the Gmail card; a connector the catalog doesn't know is
 *  external. */
export function connectorGroup(connectorId: string): ConnectorGroup {
  const id = connectorId === 'gmail' ? 'gmail_imap' : connectorId;
  return SOURCE_CATALOG.find((meta) => meta.connector_id === id)?.group ?? 'external';
}
