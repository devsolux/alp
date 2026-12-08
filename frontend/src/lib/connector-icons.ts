import {
  Bell,
  Bike,
  BookText,
  CalendarDays,
  Cloud,
  CloudSun,
  Contact,
  FileSpreadsheet,
  FileText,
  FolderOpen,
  Hash,
  HeartPulse,
  Link2,
  ListChecks,
  ListTodo,
  Mail,
  MessageCircle,
  MessagesSquare,
  Moon,
  Music,
  Newspaper,
  Package,
  PhoneCall,
  Presentation,
  Rss,
  StickyNote,
  Upload,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

const ICONS: Record<string, LucideIcon> = {
  // Google
  gmail: Mail,
  gmail_imap: Mail,
  gdrive: FolderOpen,
  gcalendar: CalendarDays,
  gcontacts: Contact,
  google_tasks: ListChecks,
  gchat: MessagesSquare,
  gdocs: FileText,
  gsheets: FileSpreadsheet,
  gslides: Presentation,
  // Apple
  apple_notes: StickyNote,
  apple_calendar: CalendarDays,
  apple_contacts: Contact,
  imessage: MessageCircle,
  apple_reminders: ListTodo,
  apple_mail: Mail,
  icloud_drive: Cloud,
  apple_music: Music,
  apple_health: HeartPulse,
  // External
  imap: Mail,
  outlook: Mail,
  slack: Hash,
  whatsapp: PhoneCall,
  dropbox: Package,
  notion: BookText,
  obsidian: FileText,
  granola: FileText,
  github_notifications: Bell,
  hackernews: Newspaper,
  news_rss: Rss,
  oura: Moon,
  spotify: Music,
  strava: Bike,
  weather: CloudSun,
  upload: Upload,
};

/** The icon of a connector, shared by the Connectors and Agents pages;
 *  `Link2` when the connector has none of its own. */
export function connectorIcon(id: string): LucideIcon {
  return ICONS[id] ?? Link2;
}
