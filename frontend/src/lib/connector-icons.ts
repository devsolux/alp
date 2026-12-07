import {
  BookText,
  CalendarDays,
  Contact,
  FileText,
  FolderOpen,
  Hash,
  Link2,
  ListChecks,
  Mail,
  MessageCircle,
  Package,
  PhoneCall,
  StickyNote,
  Upload,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

const ICONS: Record<string, LucideIcon> = {
  gmail: Mail,
  gmail_imap: Mail,
  gmail_api: Mail,
  imap: Mail,
  outlook: Mail,
  slack: Hash,
  imessage: MessageCircle,
  whatsapp: PhoneCall,
  gdrive: FolderOpen,
  dropbox: Package,
  notion: BookText,
  obsidian: FileText,
  apple_notes: StickyNote,
  granola: FileText,
  gcalendar: CalendarDays,
  apple_calendar: CalendarDays,
  gcontacts: Contact,
  apple_contacts: Contact,
  google_tasks: ListChecks,
  upload: Upload,
};

/** The icon of a data source, shared by the Data Sources and Agents pages;
 *  `Link2` when the source has none of its own. */
export function connectorIcon(id: string): LucideIcon {
  return ICONS[id] ?? Link2;
}
