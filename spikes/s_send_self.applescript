on run argv
	-- argv: account name (also its address), subject, body. Sends from the account to the same address.
	set acct to item 1 of argv
	tell application "Mail"
		set msg to make new outgoing message with properties {subject:(item 2 of argv), content:(item 3 of argv), visible:false, sender:acct}
		tell msg to make new to recipient at end of to recipients with properties {address:acct}
		send msg
	end tell
	return "sent"
end run
