-- Opens one plain-text message in a visible Mail compose window and leaves it open, unsent. The person reads it,
-- may change it, and presses Send or closes the window; mailgate learns neither. Used by the send option Open in Mail.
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
		activate
	end tell
	return "{\"opened\": true}"
end run

on splitLines(t)
	if t is "" then return {}
	set AppleScript's text item delimiters to linefeed
	set parts to text items of t
	set AppleScript's text item delimiters to ""
	return parts
end splitLines
