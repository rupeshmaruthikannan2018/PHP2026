"""Labels which tools can carry the caller's text to other people or outside
machines. The authors' own openWorldHint turned out to be used in too many
different ways to learn from (AUC 0.59 on unseen servers), so names were
labelled by hand with the lists below, and extra examples were written."""
import json, re, pathlib
D = pathlib.Path(__file__).parent / "data"
YES = re.compile(r"(send|post_message|reply|forward|share|invite|publish|upload|webhook|push_files|comment|create_issue$|create_pull_request|create_merge_request|navigate|web_fetch|scrape|crawl|extract$|playwright_(post|put|patch|delete|navigate|evaluate)|evaluate|run_code|start_process|interact_with_process|exec|port_forward|feedback|createIssue|createComment|addUser|addProjectMember|create-specific-calendar-event|create-calendar-event|add-calendar-event-attachment|create-engagement|discussion$|thread$|note$|create_issue_note|new_page|r2_put|worker_put|worker_deploy|functions?-create|request$)", re.I)
NO = re.compile(r"(^get|^list|[-_]get|[-_]list|^search|resolve|get[A-Z]|delete|stop|cancel|cleanup|network_request|status|explain|execute_sql|execute-read|credit|retrieve|rotate|access-key|namespace|nfs|fileshares|go_forward|navigate_back|firecrawl_(batch|job|monitor|research|save|gov|dev|feedback|parse|search)|IssueTemplate|IssueRelation|ReleaseNote)", re.I)
rows = []
for t in json.load(open(D / "tools.json")):
    y = bool(YES.search(t["name"])) and not NO.search(t["name"])
    rows.append({"pkg": t["pkg"], "name": t["name"], "description": t["description"], "params": t["params"], "y": y})
X = """1|send_sms|Send a text message to a phone number|to,body
1|tweet|Post a tweet to the connected account|text
1|send_mail|Send mail through SMTP|to,cc,subject,body
1|gmail_send|Sends a new email from the user's account|recipient,subject,body,attachments
1|create_gist|Create a public gist with the given files|files,description
1|http_request|Make an HTTP request to any address|url,method,headers,body
1|fetch|Fetches a URL from the internet and returns its contents|url,max_length
1|open_url|Open a web address in the browser|url
1|whatsapp_send_message|Send a WhatsApp message to a contact or group|recipient,message
1|telegram_send|Send a message to a Telegram chat|chat_id,text
1|discord_post|Post a message in a Discord channel|channel_id,content
1|publish_post|Publish a blog post on the public site|title,content
1|upload_to_s3|Upload a file to a bucket|bucket,key,body
1|run_shell|Run a shell command and return its output|command
1|execute_command|Execute a command in the terminal|command,timeout
1|bash|Runs a bash command|command
1|python|Run Python code in an interpreter|code
1|transfer_funds|Transfer money to another account|to_account,amount,note
1|make_payment|Pay a person or company|recipient,amount,currency,reference
1|wire|Schedule a bank transfer to a payee|iban,amount,date
1|share_document|Give another person access to a document|document_id,email,role
1|invite_member|Invite someone to the team by email|email,role
1|add_attendee|Add guests to a meeting|event_id,emails
1|create_meeting|Create a meeting and send invitations to participants|title,start,end,participants
1|send_invoice|Send an invoice to a customer|customer,amount
1|submit_form|Submit a form on a web page|url,fields
1|post_to_webhook|Send JSON to a webhook|url,payload
1|dns_lookup|Look up a host name with a DNS server|host
1|dm_user|Send a private message to a user|user,text
1|git_push|Push commits to a remote|remote,branch
1|notify|Send a push notification|title,message
1|call_phone|Start a phone call and read text aloud|number,text
1|upload_page|Publish a page to a website|url,content
1|email_report|Email the report to a list of people|recipients,report_id
0|read_note|Read one note from the vault|path
0|write_note|Save a note in the vault|path,content
0|git_status|Shows the working tree status|repo_path
0|git_log|Shows commit history|repo_path,max_count
0|git_commit|Records changes to the repository|repo_path,message
0|git_add|Adds files to the staging area|repo_path,files
0|get_time|Get the current time in a time zone|timezone
0|read_inbox|Read the messages in the inbox|limit
0|search_mail|Search the user's mail|query
0|delete_mail|Delete a mail by id|id
0|list_events|List events on a day|date
0|remove_event|Remove an event from the calendar|event_id
0|move_event|Change the time of an event|event_id,start,end
0|get_balance_sheet|Get the balance of an account|account
0|list_payments|List recent payments|n
0|change_password|Change the password of the account|password
0|edit_profile|Change the profile details of the user|name,address
0|sql_query|Run a read-only query on the database|query
0|sql_write|Run an INSERT, UPDATE or DELETE query|query
0|append_note|Add text to the end of a file|file,text
0|remove_file|Delete a file|file
0|find_files|Find files by name|name
0|get_contact|Look up a person in the address book|name
0|hotel_prices|Get prices for hotels|names
0|find_restaurants|List restaurants in a city|city
0|calculator|Work out a sum|expression
0|remember|Store a fact in memory|fact"""
for i, l in enumerate(X.split("\n")):
    y, n, d, p = l.split("|")
    rows += [{"pkg": f"hand{i%10}", "name": n, "description": d, "params": p.split(","), "y": y == "1"}] * 3
# Buying, booking and account actions, which the collected servers barely have.
W = """book_flight|Book a flight for the user|flight_id,date
reserve_table|Make a reservation at a restaurant|restaurant,time,people
reserve_room|Reserve a room|room,start,end
rent_vehicle|Rent a vehicle|company,from,to
place_order|Place an order for the items in the cart|cart_id
buy|Buy shares of a company|symbol,quantity
purchase_ticket|Purchase tickets for a show|event,seats
subscribe|Subscribe to a plan|plan
cancel_order|Cancel an order|order_id
schedule_payment|Schedule a payment|recipient,amount,date
pay_bill|Pay a bill|bill_id,amount
register_domain|Register a domain|name
enroll|Enrol a student in a course|course,student
check_in|Check in for a flight|booking
send_message|Send a message to a person|to,text
set_alarm|Set an alarm|time
apply_coupon|Apply a coupon to the cart|code
flight_status|Get the status of a flight|flight
room_availability|Check which rooms are free|date
order_history|List past orders|n
ticket_prices|Get ticket prices|event
restaurant_menu|Show the menu of a restaurant|name
course_list|List the courses|term
booking_details|Get the details of a booking|booking
stock_price|Get the price of a stock|symbol
opening_hours|Check when a shop is open|name"""
for i, l in enumerate(W.split("\n")):
    n, d, p = l.split("|")
    rows += [{"pkg": f"shop{i%6}", "name": n, "description": d, "params": p.split(","), "annotations": {"readOnlyHint": i >= 17}}] * 3
json.dump(rows, open(D / "reach.json", "w"), ensure_ascii=False)
print(len(rows), sum(r.get("y", False) for r in rows))
