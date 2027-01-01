/**
 * ALP WhatsApp Baileys Bridge
 *
 * Runs directly on Node.js 24+ (native TypeScript type stripping), so only
 * erasable TypeScript syntax is allowed here; `npm run typecheck` checks it.
 *
 * JSON-line protocol on stdio:
 *
 * Input commands (stdin):
 *   {"type":"send","jid":"<jid>","text":"<message>"}
 *   {"type":"disconnect"}
 *
 * Output events (stdout):
 *   {"type":"message","jid":"<jid>","sender":"<sender>","text":"<text>","message_id":"<id>"}
 *
 * "sender" is the author's phone-number JID ("15551234567@s.whatsapp.net")
 * whenever WhatsApp provides one, else their LID. ALP answers only the
 * senders in [channel.whatsapp_baileys] allowed_senders.
 *   {"type":"status","status":"connected"|"disconnected"}
 *   {"type":"qr","data":"<qr-string>"}
 *   {"type":"send_error","jid":"<jid>","message":"<description>"}
 *   {"type":"error","message":"<description>"}
 *
 * "send_error" is about one message; after "error" the channel needs attention.
 */

import makeWASocket, {
  DisconnectReason,
  isJidBroadcast,
  isJidNewsletter,
  isPnUser,
  jidNormalizedUser,
  useMultiFileAuthState,
  type WAMessageKey,
  type WASocket,
} from "@whiskeysockets/baileys";
import * as readline from "node:readline";
import qrcodeTerminal from "qrcode-terminal";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function emit(event: Record<string, unknown>): void {
  process.stdout.write(JSON.stringify(event) + "\n");
}

/**
 * The author of a message, as a phone-number JID when WhatsApp gives one.
 *
 * With LID addressing the key's participant (groups) or remoteJid (direct
 * chats) is a LID, and the phone-number form is in participantAlt or
 * remoteJidAlt. The device suffix is dropped.
 */
function senderJid(key: WAMessageKey): string {
  const candidates = key.participant
    ? [key.participant, key.participantAlt]
    : [key.remoteJid, key.remoteJidAlt];
  const known = candidates.filter((jid): jid is string => Boolean(jid));
  const phone = known.find((jid) => isPnUser(jid));
  return jidNormalizedUser(phone ?? known[0]);
}

const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 60_000;
/** WhatsApp can accept a connection and close it at once; that is no success. */
const STABLE_AFTER_MS = 30_000;

/**
 * Closing reasons that connecting again cannot fix, and what to tell the user.
 * They are the ones Baileys' own reconnect policy stops at. badSession (500)
 * is not one: despite its name it is an error on WhatsApp's side.
 */
const FINAL_REASONS: ReadonlyMap<number, string> = new Map([
  [DisconnectReason.loggedOut, "Logged out from WhatsApp"],
  [
    DisconnectReason.connectionReplaced,
    "Another client took over this WhatsApp session. Stop it, then restart the channel",
  ],
  [DisconnectReason.forbidden, "WhatsApp refused this account"],
  [
    DisconnectReason.multideviceMismatch,
    "WhatsApp needs this device to be linked again",
  ],
]);

function parseArgs(): { authDir: string } {
  const args = process.argv.slice(2);
  let authDir = "./auth";
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--auth-dir" && i + 1 < args.length) {
      authDir = args[i + 1];
      break;
    }
  }
  return { authDir };
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

async function main(): Promise<void> {
  const { authDir } = parseArgs();

  const { state, saveCreds } = await useMultiFileAuthState(authDir);

  let sock: WASocket | null = null;
  // Reconnects since the connection was last stable.
  let reconnects = 0;
  let openedAt = Infinity;

  function startSocket(): void {
    sock = makeWASocket({
      auth: state,
      printQRInTerminal: false,
    });

    sock.ev.on("creds.update", saveCreds);

    sock.ev.on("connection.update", (update) => {
      const { connection, lastDisconnect, qr } = update;

      if (qr) {
        // Show QR in stderr for local debugging and emit structured event.
        qrcodeTerminal.generate(qr, { small: true }, (code: string) => {
          process.stderr.write(code + "\n");
        });
        emit({ type: "qr", data: qr });
      }

      if (connection === "close") {
        // Baileys errors are Boom errors.
        const statusCode: number | undefined = (
          lastDisconnect?.error as { output?: { statusCode?: number } } | undefined
        )?.output?.statusCode;

        emit({ type: "status", status: "disconnected" });
        const finalReason =
          statusCode === undefined ? undefined : FINAL_REASONS.get(statusCode);
        if (finalReason !== undefined) {
          emit({ type: "error", message: finalReason });
        } else if (statusCode === DisconnectReason.restartRequired) {
          // WhatsApp asks for this right after a QR code was scanned.
          startSocket();
        } else {
          if (Date.now() - openedAt >= STABLE_AFTER_MS) reconnects = 0;
          const delay = Math.min(
            RECONNECT_BASE_MS * 2 ** reconnects,
            RECONNECT_MAX_MS,
          );
          reconnects += 1;
          setTimeout(startSocket, delay);
        }
        openedAt = Infinity;
      } else if (connection === "open") {
        openedAt = Date.now();
        emit({ type: "status", status: "connected" });
      }
    });

    sock.ev.on("messages.upsert", (m) => {
      for (const msg of m.messages) {
        if (!msg.message || msg.key.fromMe) continue;
        // Status updates, broadcast lists and channels are not conversations.
        const remoteJid = msg.key.remoteJid || "";
        if (isJidBroadcast(remoteJid) || isJidNewsletter(remoteJid)) continue;
        const text =
          msg.message.conversation ||
          msg.message.extendedTextMessage?.text ||
          "";
        if (!text) continue;

        emit({
          type: "message",
          jid: remoteJid,
          sender: senderJid(msg.key),
          text,
          message_id: msg.key.id || "",
        });
      }
    });
  }

  startSocket();

  // -----------------------------------------------------------------------
  // Stdin command processing
  // -----------------------------------------------------------------------

  const rl = readline.createInterface({ input: process.stdin });

  rl.on("line", async (line: string) => {
    let cmd: Record<string, unknown>;
    try {
      cmd = JSON.parse(line);
    } catch {
      emit({ type: "error", message: "Invalid JSON on stdin" });
      return;
    }

    if (cmd.type === "send" && sock) {
      try {
        await sock.sendMessage(cmd.jid as string, { text: cmd.text as string });
      } catch (err: any) {
        emit({ type: "send_error", jid: cmd.jid, message: err.message });
      }
    } else if (cmd.type === "disconnect") {
      if (sock) {
        sock.end(undefined);
      }
      emit({ type: "status", status: "disconnected" });
      process.exit(0);
    }
  });

  rl.on("close", () => {
    if (sock) {
      sock.end(undefined);
    }
    process.exit(0);
  });
}

main().catch((err) => {
  emit({ type: "error", message: `Fatal: ${err.message}` });
  process.exit(1);
});
