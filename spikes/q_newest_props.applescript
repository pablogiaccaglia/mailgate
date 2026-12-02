on run argv
	set n to (item 2 of argv) as integer
	tell application "Mail"
		set mb to mailbox "INBOX" of account (item 1 of argv)
		set ids to id of (messages 1 thru n of mb)
		set subs to subject of (messages 1 thru n of mb)
		set ds to date received of (messages 1 thru n of mb)
		return (count of ids) as text
	end tell
end run
