on run argv
	tell application "Mail"
		set mb to mailbox "INBOX" of account (item 1 of argv)
		set m to first message of mb whose id is ((item 2 of argv) as integer)
		return (length of (subject of m as text)) as text
	end tell
end run
