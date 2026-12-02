on run argv
	tell application "Mail"
		set mb to mailbox "INBOX" of account (item 1 of argv)
		return id of message 1 of mb
	end tell
end run
