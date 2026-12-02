on run argv
	-- argv: account name, expected id of the newest INBOX message, target mailbox name.
	-- Creates the target mailbox if missing and moves the newest INBOX message there, only if its id matches.
	set acct to item 1 of argv
	set expected to (item 2 of argv) as integer
	set target to item 3 of argv
	tell application "Mail"
		set a to account acct
		if not (exists mailbox target of a) then
			tell a to make new mailbox with properties {name:target}
			delay 3
		end if
		set m to message 1 of mailbox "INBOX" of a
		set mid to id of m
		if mid is not expected then return "refused: newest inbox message has id " & mid
		move m to mailbox target of a
	end tell
	return "moved " & mid
end run
