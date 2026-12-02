-- Creates a plain-text draft and saves it to the account's Drafts mailbox. Never sends.
-- The compose window is visible for about a second: a hidden one did not save on an IMAP account (Aruba), and Mail
-- cannot close a hidden outgoing message, so each one stayed open until Mail quit (checked 2 Dec 2026).
-- argv: sender address, subject, body, to (one address per line), cc (same), bcc (same)
on run argv
	set senderAddr to item 1 of argv
	set subj to item 2 of argv
	set bodyText to item 3 of argv
	tell application "Mail"
		set msg to make new outgoing message with properties {subject:subj, content:bodyText, visible:true, sender:senderAddr}
		tell msg
			repeat with addr in my splitLines(item 4 of argv)
				make new to recipient at end of to recipients with properties {address:(contents of addr)}
			end repeat
			repeat with addr in my splitLines(item 5 of argv)
				make new cc recipient at end of cc recipients with properties {address:(contents of addr)}
			end repeat
			repeat with addr in my splitLines(item 6 of argv)
				make new bcc recipient at end of bcc recipients with properties {address:(contents of addr)}
			end repeat
		end tell
		save msg
		set mid to id of msg
		delay 1
		close msg saving yes
	end tell
	return "{\"outgoing_id\": " & mid & "}"
end run

on splitLines(t)
	if t is "" then return {}
	set AppleScript's text item delimiters to linefeed
	set parts to text items of t
	set AppleScript's text item delimiters to ""
	return parts
end splitLines
