-- Sends one plain-text message. mailgate calls it only after the policy and, where required, the person agreed.
-- The compose window is visible until Mail sends it, for the reasons given in draft.applescript.
-- argv: sender address, subject, body, to (one address per line), cc (same), bcc (same)
on run argv
	tell application "Mail"
		set msg to make new outgoing message with properties {subject:(item 2 of argv), content:(item 3 of argv), visible:true, sender:(item 1 of argv)}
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
		set ok to send msg
	end tell
	return "{\"sent\": " & (ok as text) & "}"
end run

on splitLines(t)
	if t is "" then return {}
	set AppleScript's text item delimiters to linefeed
	set parts to text items of t
	set AppleScript's text item delimiters to ""
	return parts
end splitLines
