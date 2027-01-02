"""Built-in skills: time and date, the laptop itself, weather, web search, reminders and timers.

Each skill is a policy kind with one handler; the gate runs it. `match()` maps a normalised
transcript to an Action, or None so the request goes to the brains.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import html
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ahmad import agenda, agents, laptop, laree, outreach, schedules, small
from ahmad.agenda import CONTROL as _CONTROL
from ahmad.brains import hide_keys
from ahmad.core import studio, videos
from ahmad.core.config import Settings
from ahmad.core.store import get_state, is_halted, now, repeat_words, set_state, turns
from ahmad.intents import normalise
from ahmad.mail import Letter, Mail, MailError
from ahmad.policy import Action, Failed, Gate, journal

_NUM = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty five": 45,
    "fifty": 50,
    "sixty": 60,
    "ninety": 90,
    # three and thirty as his accent gets them heard
    "tree": 3,
    "tutty": 30,
}
_UNIT = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600}
_N = r"(?:\d+|forty five|" + "|".join(k for k in _NUM if k != "forty five") + r")"
_ONE = rf"{_N}\s*(?:second|sec|minute|min|hour|hr)s?"
_HALF = r"and (?:a half|half(?! (?:an?|the|of)\b))"  # "one hour and half" too
# one group: "half an hour", "an hour and a half", "1 hour and 30 minutes" (no "and a second coat")
DUR = rf"(half an hour|{_N}\s*(?:hour|hr)s? {_HALF}|{_ONE}(?:(?: and | (?!an? )){_ONE})*)"
_PART = re.compile(rf"\b({_N})\s*(second|sec|minute|min|hour|hr)s?( {_HALF})?")
_LONGEST = 366 * 86400  # seconds; far bigger numbers overflow a date
CLOCK = r"(\d{1,2})(?::|\s)?(\d{2})?(?: ?o ?clock)?\s*(am|pm|a m|p m)?"

_TIME = re.compile(
    r"^(?:what(?:s| is) the time(?: now)?|what time is it(?: now)?|time now|what time now|"
    r"tell me the time)$"
)
_DATE = re.compile(
    r"^(?:what(?:s| is) (?:the date|todays date|the day)(?: today)?|what day is (?:it|today)|"
    r"whats today)$"
)
_THIS = r"(?:(?:my|the|this) )?(?:laptop|computer|pc)"
# Questions Windows itself answers (laptop.py). Whole sentences only: "how do I save battery" is for a brain.
_LAPTOP = [
    (what, re.compile(rf"^(?:(?:tell me|check) )?(?:{asked})(?: (?:right )?now)?$"))
    for what, asked in (
        (
            "battery",
            rf"how much battery(?: life| power)?(?: (?:do i have|does {_THIS} have|is))?(?: left)?"
            rf"(?: (?:on|in) {_THIS})?"
            rf"|(?:(?:whats|what is|hows|how is) )?(?:my |the )?(?:{_THIS}s? )?"
            r"battery(?: level| percent| percentage| status| life)?(?: at| like)?"
            rf"|am i (?:plugged in|charging)|is {_THIS} (?:plugged in|charging)",
        ),
        (
            "memory",
            rf"how much (?:ram|memory)(?: (?:do i have|does {_THIS} have|is))?"
            rf"(?: (?:free|left|in use|being used))?(?: (?:on|in) {_THIS})?"
            r"|(?:(?:whats|what is) )?(?:my |the )?(?:ram|memory) usage",
        ),
        (
            "disk",
            r"how much (?:(?:disk|hard disk|drive|storage) )?(?:space|storage)"
            rf"(?: (?:do i have|does {_THIS} have|is(?: there)?))?(?: (?:free|left))?"
            rf"(?: (?:on|in) (?:{_THIS}|(?:my |the )?(?:disk|drive|c drive)))?"
            rf"|how full is (?:{_THIS}|(?:my |the )?(?:disk|drive|storage))",
        ),
        (
            "uptime",
            rf"how long has {_THIS} been (?:on|running|up)(?: for)?"
            r"|(?:(?:whats|what is) )?(?:my |the )?uptime",
        ),
        (
            "specs",
            r"what (?:laptop|computer|pc) (?:is this|do i have|am i (?:using|on))"
            r"|(?:(?:what are|whats) )?(?:my|this|the) (?:laptop|computer|pc)s? specs"
            r"|(?:tell me )?about (?:this|my) (?:laptop|computer|pc)"
            rf"|what (?:processor|cpu|graphics card|gpu) (?:do i have|is this|does {_THIS} have)"
            r"|(?:what|which) (?:version of )?windows (?:version )?"
            r"(?:do i have|is this|am i (?:on|using|running))",
        ),
        ("status", rf"how(?:s| is) {_THIS} doing|(?:my |the )?(?:laptop|computer|pc) status"),
    )
]
_WEATHER = re.compile(
    r"\b(?:weather|going to rain|will it rain|is it raining|how hot (?:is it|will it be|is today)"
    r"|todays temperature"
    r"|temperature (?:like|outside|today|tonight|tomorrow|now|right now|is it|will it be))\b"
    r"|^(?:(?:whats|what is) )?the temperature"
    r"(?: in (?!(?:the|my(?! area)|your|an?|this)\b)\w+(?: \w+){0,2})?$"  # not an oven's or the sun's
)
# another place or day than the forecast covers; "in the evening" and "in celsius" are neither
_WEATHER_IN = re.compile(
    r" in (?!(?:the (?:morning|afternoon|evening|next|day)|celsius|fahrenheit|degrees|my area|general|here"
    r"|an? |\d))(.+?)"
    r"(?: (?:like|today|tonight|now|right now|please))*$"
)
_WEATHER_DAY = re.compile(
    r"\b(?:day after (?:tomorrow|tmrw?)|(tomorrow|tmrw?)"
    r"|days|week|weekend|month|yesterday|(?:mon|tues|wednes|thurs|fri|satur|sun)day)s?\b"
)
_HARDWARE = re.compile(r"\b(cpu|processor|gpu|laptop|computer|pc|battery)\b")  # their heat is no weather
_MY = r"my (?:(?:google|one|hard|usb|work|text|whatsapp|personal|old|new) )?"
_MY_PLACES = (
    r"(?:folders?|downloads|desktop|laptop|computer|pc|(?:one)?drive|photos|pictures|calendar|contacts)"
    r"(?: folder)?"
)
_SEARCH_MINE = re.compile(  # the owner's own things: the words must not go to a search engine
    rf"^(?:search|look up|google) (?:(?:in |through )?{_MY}|.* in {_MY})"
    r"(?:e ?mails?|mail|inbox|gmail|notes|messages|documents|files)\b"
    # what is on the laptop, or says it is. Only "google" or "search the web for" sends those words out: how a
    # request starts does not tell a question from the name of a file
    rf"|^(?:search|look up|google) (?:in |through )?{_MY}{_MY_PLACES}(?: for .+)?(?: please)?$"
    rf"|^(?:search|look up) (?!(?:the web|online|google) for\b).+ (?:in|on) {_MY}{_MY_PLACES}(?: please)?$"
)
CANT_SEARCH = (
    "I can't search your email, notes or files, so I haven't looked. "
    "If you meant the web, say search the web for it."
)
_SEARCH = re.compile(r"^(?:search (?:the web |online )?for|search|look up|google) (.+)$")
_BRIEF = re.compile(
    r"^(?:(?:give me |read me |tell me )?(?:my |the )?(?:morning )?(?:brief|briefing)|brief me|catch me up"
    r"|good morning)$"
)
_EVENING = re.compile(r"^(?:good evening|(?:give me |do )?(?:my |the )?evening check ?-?in)$")
_SWITCH = re.compile(
    r"^(?:turn|switch) (on|off) (?:my |the )?"
    r"(?:(morning brief(?:ing)?)|(evening check ?-?ins?)"
    r"|((?:(?:laree )?weekly|laree|monday) plan(?: for laree)?)"
    r"|(?:battery |laptop )?(?:warnings|nudges)"
    r"|((?:(?:laree|promo) )?(?:videos|vids|video making)(?: for laree)?)"
    r"|((?:(?:auto|automatic|night|nightly|screens?|display) )*(?:dimming|dimmer)(?: at night)?))$"
)
# not "pause the videos": that can be what is playing
_THESE = (
    r"(?:(?:the|any|more|my|new|short|promo|promotional|promotion|marketing|laree|laree s|larees|youtube) )*"
    r"(?:videos|vids|reels|shorts)"
)
_NO_VIDEOS = re.compile(
    r"^(?:(?:please|can you|could you|ok|okay|now) )*"
    rf"(?:(?:stop|pause|quit|dont|do not) (?:making|make|creating|create|posting|post|uploading|upload)"
    rf" {_THESE}"
    rf"|(?:stop|no more) {_THESE}(?= (?:for|about) laree)|no more {_THESE}"
    rf"|(?:turn|switch) (?:{_THESE}|(?:the )?video making) off|stop (?:the )?video making)"
    r"(?: (?:for|about) (?:laree|me))*(?: (?:please|now|for now|today|any ?more))*$"
)
_SWITCHES = {  # what the owner can turn off: its note in the state table, and what it is called aloud
    "brief": "morning brief",
    "checkin": "evening check-in",
    "plan": "weekly plan for Laree",
    "warnings": "battery and drive warnings",
    "video": "video making",
    "dim": "dimming of the screens at night",
}
NO_WEATHER = "I couldn't get the weather just now."
_ASK = r"(?:(?:can you|could you|please) )*"  # "can you check my email"
_MAIL = re.compile(
    rf"^{_ASK}(?:(?:do i have|have i got|is there|are there) (?:any )?(?:new |unread )?(?:e ?mails?|mail)"
    r"|(?:any|check|read|show) (?:me )?(?:my |your )?(?:new |unread )?"
    r"(?:e ?mails?|mail|inbox|gmail)(?: account)?"
    r"|whats in (?:my|your) inbox)(?: today| now)?(?: please)?$"
)
# "check the support email", "read me my new emails please"; never "personal", send, open
_MAIL_LOOSE = re.compile(
    rf"^{_ASK}(?:check|read|show|see|look at) (?!.*\b(?:how|about)\b)"
    r"(?!.*\b(?:personal|send|write|open|delete|forward|compose)\b)"
    r"(?:\w+ ){0,4}?(?:e ?mails?|mail|inbox|gmail)(?: account)?(?: please)?$"
)
_MAIL_DRAFT = re.compile(
    rf"^{_ASK}(?:(?:draft|write|prepare|make) (?:me )?(?:some |my |the |a )?(?:email )?"
    r"(?:replies|responses|reply|drafts)"
    r"(?: (?:to|for) (?:my |the )?(?:new |unread )?(?:emails?|mail|messages))?"
    r"|reply to my (?:new |unread )?(?:e ?mails?|mail))(?: please)?$"
)
_DICE = re.compile(r"^(?:roll|throw)(?: (a|an|one|two|three|four|five|six|\d+))? (?:dice|die)$")
_COIN = re.compile(r"^(?:(?:flip|toss)(?: a| the)? coin|heads or tails)$")
_NUMBER = re.compile(
    r"^(?:(?:pick|choose|give me)(?: me)?(?: a)?(?: random)? number|(?:a )?random number)"
    r"(?: (?:between|from) (\d+) (?:and|to) (\d+))?$"
)
_NEWS = re.compile(
    r"^(?:(?:read|give|tell) (?:me )?(?:the |todays |my )?(?:news|headlines)|whats (?:in )?the news"
    r"|any news|whats happening in the world)$"
)
_NOTES_READ = re.compile(r"^(?:read (?:me )?my notes|whats in my notes|what notes do i have)$")
_HELP = re.compile(
    r"^(?:what (?:all |else )?can you (?:do|help me with)(?: for me| on this call| on my laptop)?"
    r"|what do you do|what are you (?:capable of|able to do)"
    r"|what are your (?:skills|features|abilities|capabilities)"
    r"|how can you help(?: me)?)$"
)
NEWS_COUNT = 5
NEWS_BYTES = 300_000
NEWS_WAIT = 8  # seconds for the whole fetch: httpx's own timeout is per phase, so a slow drip never trips it
# every repeat is bounded and stops at the next <item or <title>, so a hostile feed cannot make this quadratic
_TITLE = re.compile(
    r"<item\b(?:(?!<item\b).){0,2000}?<title>((?:(?!<item\b|<title>).){0,500}?)</title>", re.S
)
_NOTE_STAMP = re.compile(r"^- \d{4}-\d\d-\d\d \d\d:\d\d: ")
CAN_DO = (
    "I can tell you the time, the date, the weather and the news, and how your laptop is doing. "
    "I set timers and reminders, keep notes and a to-do list, search the web, give you your brief, "
    "and look at your new email and draft replies. I turn the volume up or down, play or pause the music, "
    "lock the laptop and tidy your desktop. I also do marketing, HR and operations for Laree. "
    "I have 20 agents too, such as a chief of staff and a contract reader: say ask my chief of staff. "
    "With your key I open programs and work the laptop for you. "
    "Just ask."
)
CAN_DO_AWAY = (  # on a call or by text when the phone is limited: email is refused
    "I can tell you the time, the date, the weather and the news, and how your laptop is doing. "
    "I set timers and reminders, keep notes and a to-do list, search the web and give you your brief. "
    "I do marketing, HR and operations for Laree. "
    "I also work the laptop for you: programs, files, the volume, music and the lock. Just ask."
)
CAN_DO_PHONE = CAN_DO.replace("With your key I open", "I also open")
LAPTOP_BY_TEXT = 'For the laptop, first say "let me control the laptop by text" when you\'re at it.'
FAILING = ("isn't", "aren't")
NO_MAIL = "I haven't got your Gmail yet. Your address and an app password go in my settings file."
NO_LAREE_MAIL = "I haven't got the Laree mailbox and coach list yet. They go in my settings file."
FOR_AGENTS = "agents"  # the target of a look at mail or the calendar for one of the owner's agents
HOLD = 12 * 3600  # seconds that what one yes had read waits for the next yes of the same regular run
AGENT_READY = "Okay, I've got it ready. Ask your agent again now."
MAIL_LISTED = 5  # senders read out in one go
DRAFTS_MAX = 5  # mails answered in one go
DRAFT_LEFT = 1200  # characters kept of a draft
DRAFTED_KEPT = 200  # mails remembered as answered, so a second "draft my replies" does not repeat them
MAIL_WAIT = 10  # seconds the brief waits for Gmail
_TIMER = re.compile(rf"^(?:set |start )?(?:a |an )?(?:timer (?:for )?{DUR}|{DUR} timer)$")
_AFTER = rf"(?:(?:in|after) {DUR}(?: from now)?|{DUR} from now)"
_IN = re.compile(rf"^remind me {_AFTER}(?: (.+))?$")
_IN_END = re.compile(rf"^remind me (.+?) {_AFTER}$")
_LONG = rf"{_N} (?:day|week|month|year)s?"
_TENS = r"(?:twenty|thirty|tutty|forty|fifty|sixty|seventy|eighty|ninety)"
_SPLIT = re.compile(  # task|duration, with one amount of time cut in two between them
    rf"(?:\b(?:(?!an? ){_N} point|hundred(?!\|(?:\d|an? ))(?: and)?"
    rf"|(?:in|after) {_N} hundred|{_LONG} and|quarters? of)\|"
    rf"|\bfor\|{_ONE} (?:and )?{_ONE}"
    # "1 day|3 hours", not "2 pills a day|3 hours", "buy food for 3 days|3 hours" or "stay 2 days|10 minutes"
    rf"|(?:^|\b(?!(?:for|the|these|our|next|last|past|first|{_TENS})\b)\w+ )(?:{_TENS} )?(?!an? ){_LONG}"
    rf"\|(?!an? ){_N}\s*(?:hour|hr|day|week)s?\b"
    rf"|\b{_TENS}\|(?:one|two|three|tree|four|five|six|seven|eight|nine)\b)"
)
_MINUTES = re.compile(
    rf"(?:and )?(?:\d\d|fifteen|twenty|thirty|tutty|forty|fifty|a quarter)\b|and (?:{_N}|quarter)\b"
)
# "1.5 hours from now to eat" and "one point five hours from now", as they come, and "in 1 day 3 hours to eat"
_SPLIT_FIRST = re.compile(
    rf"^remind me (?!(?:{_AFTER}|{_LONG} from now)\b)"  # "forty five days from now" is one number
    rf"(?:(?:{_N} |{_N} point )(?:{DUR}|{_LONG}) (?:from now|later)"
    rf"|(?:(?:in|after) )?{_LONG}(?: and | (?!an? ))(?:{_ONE}|{_LONG}))\b"
)
# what normalise takes away: "in 1½ hours", "in 1/2 hour", and then "5/1 at 6 pm"
_FRACTION = r"(?:\d{1,2} ?)?(?:[¼½¾]|\d/\d)[ -]?(?:h(?:ou)?rs?|min(?:ute)?s?)\b"
_SIGN_FIRST = re.compile(rf"\bme (?:up )?(?:(?:in|after) )?{_FRACTION}", re.I)
_SLASHED = (
    r"\b(?:(?:0?[1-9]|[12]\d|3[01])/(?:0?[1-9]|1[0-2])|(?:0?[1-9]|1[0-2])/(?:1[3-9]|2\d|3[01]))(?:/\d+)?"
)
_SIGN = re.compile(
    rf"\b(?:in|after) {_FRACTION}(?:\W*please)?\W*$"
    rf"|(?:{_FRACTION}|\d[.,]\d+ ?(?:h(?:ou)?rs?|min(?:ute)?s?|days?|weeks?)) from now\b"
    rf"|(?:\bme|\bon) {_SLASHED}(?=\W*$| (?:at|to)\b)|{_SLASHED} at\b",
    re.I,
)
_DELAY_FIRST = re.compile(rf"^\w+ me (?:up )?{_AFTER}\b")
_MONTHS = "january february march april may june july august september october november december".split()
_WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_MONTH = rf"(?:{'|'.join(_MONTHS)})"
_WEEKDAY = rf"(?:{'|'.join(_WEEKDAYS)})"
_ORD = r"(?:st|nd|rd|th)"
_PARTS = r"(?:morning|afternoon|evening|night)"
_ON = (  # the days and dates a reminder can be set on
    rf"(?:(?:(?P<rel>on|this|next) )?(?P<wday>{_WEEKDAY})(?: (?P<wpart>{_PARTS}))?"
    rf"|(?:on )?(?:the )?(?P<dom>\d{{1,2}}){_ORD}? (?:of )?(?P<month>{_MONTH})(?: (?P<year>20\d\d))?"
    rf"|(?:on )?(?P<month2>{_MONTH}) (?:the )?(?P<dom2>\d{{1,2}}){_ORD}?(?: (?P<year2>20\d\d))?"
    rf"|on the (?P<nth>\d{{1,2}}){_ORD}"
    r"|(?P<after>(?:on )?(?:the )?day after tomorrow)"
    rf"|(?:in|after) (?P<n>{_N}) (?P<unit>day|week)s?(?: time)?"
    rf"|(?P<n2>{_N}) (?P<unit2>day|week)s? from now)"
)
_ON_PLAIN = re.sub(r"\?P<\w+>", "?:", _ON)  # the same, to use more than once inside one pattern
# Day names as his accent gets them heard. Read as the day only where a day says when: after "on", "next" or
# "this", first, before "at 6", or last. "buy fry day snacks" stays as it is.
_HEARD = {
    "fry day": "friday",
    "wensday": "wednesday",
    "wenesday": "wednesday",
    "mon day": "monday",
    "tues day": "tuesday",
    "choose day": "tuesday",
    "thurs day": "thursday",
    "tursday": "thursday",
    "satur day": "saturday",
    "sun day": "sunday",
}
_MISHEARD = re.compile(
    rf"(?:(?<=\bon )|(?<=\bnext )|(?<=\bthis )|(?<=\bevery )|(?<= me ))(?:{'|'.join(_HEARD)})\b"
    rf"|\b(?:{'|'.join(_HEARD)})(?= at \d|$)"
)
# "jan 5", "on fri", "5/1", "tmr": days these rules don't read
_DAY3 = r"(?:mon|tues?|weds?|thurs?|thu|fri|sat|sun)"
_MONTH3 = r"(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)"
_SHORT = (
    rf"(?:(?:every|on|next|this) {_DAY3}|on (?:20\d\d )?\d{{1,2}} \d{{1,2}}(?: (?:20)?\d\d)?"
    rf"|(?:on )?(?:the )?\d{{1,2}}{_ORD}? (?:of )?{_MONTH3}(?: 20\d\d)?"
    rf"|(?:on )?{_MONTH3} \d{{1,2}}{_ORD}?(?: 20\d\d)?"
    rf"|(?:mon|tues?|weds?|thurs?|thu|fri)|(?:sat|sun) {_PARTS}|tmrw?)"  # "sat" and "sun" are words too
    rf"(?: {_PARTS})?"
)
_SHORT_DATE = re.compile(rf"^{_SHORT}\b|\b{_SHORT}$")
_WHEN = re.compile(  # a few words that say when: a date, a day, a part of the day, or a clock time
    rf"(?:(?P<date>{_ON})"
    r"|(?P<day>tomorrow|this|in the|at) (?P<part>morning|afternoon|evening|night)"
    r"|(?P<word>today|tomorrow|tonight)|(?:at )?(?:12 )?(?P<name>midnight|noon|midday)"
    rf"|(?:at )?(?P<clock>{CLOCK}))(?= |$)"
)
AMPM = _WHEN.groups  # CLOCK's hour, minute and am or pm are the last three groups
_WHEN_LAST = re.compile(rf"(?<= ){_WHEN.pattern}$")
_ABOUT = re.compile(
    r"(?:^| )(?:for|of|about|before|until|from|to|past|till|the|or|and|after|around"
    r"|(?<!drop )(?<!stop )(?<!come )(?<!swing )(?<!pop )by)$"
)  # "a table for tonight": tonight is the task
_PLEASE = re.compile(
    r"^(?:(?:please|can you|could you|will you|would you) )+(?=(?:remind|call|ring|phone|wake) me )"
)
# "call me a taxi" is no call: what follows has to say when, or what about
_CALL = re.compile(r"^(?:(?:call|ring|phone) me(?: back| again)?|(?P<wake>wake me(?: up)?)) (?P<rest>.+)$")
_QUESTION = r"(?:of )?(?:what|whats|who|whos|how|hows|why|where|when|which)\b"
# Repeats, and the days no reminder can be set on. They count only where they say when: next to the time, or
# ending the sentence. "buy the friday paper" is a task. What _repeating can't read of them is refused.
_REPEAT = (
    r"(?:every ?day|daily|weekly|monthly|(?:on )?(?:weekdays|weekends)"
    rf"|(?:every|each) (?:single |other )?(?:{_N} )?"
    r"(?:day|weekday|morning|afternoon|evening|night|week|weekend|month|year|hour|minute)s?"
    rf"(?: {_PARTS})?|(?:every|each) (?:single )?{_WEEKDAY}s?(?: {_PARTS})?)"
)
_SPAN = rf"{_N} (?:month|year)s?"
_LATER = (
    rf"(?:{_REPEAT}|(?:(?:on|this|next) )?{_WEEKDAY}(?:s| week)"
    r"|(?:on|over|at) the weekend|on (?:christmas|boxing|new years) (?:day|eve)"
    rf"|(?:next|this) (?:week|weekend|month|year)|(?:in|after) {_SPAN}|{_SPAN} from now)"
)
# at most three in a row below: "11 11 11..." can be cut into slots in very many ways, and each would be tried
_SLOT = (
    rf"(?:(?:at )?(?:{CLOCK}|(?:12 )?(?:midnight|noon|midday))|{_AFTER}|tomorrow"
    rf"|(?:tomorrow|in the|at) (?:morning|afternoon|evening|night)|{_ON_PLAIN})"
)
_SLOT_TODAY = rf"(?:{_SLOT}|today|tonight|this (?:morning|afternoon|evening|night))"
_MERELY = r"(?<!for )(?<!about )(?<!of )(?<!before )(?<!until )(?<!the )(?<!next )(?<!this )"
_NOT_NOW = re.compile(
    rf"^remind me (?!{_QUESTION})"
    rf"(?:(?:{_SLOT_TODAY} ){{0,3}}{_LATER}\b"
    # "get ready for monday tonight at 8" is a task for tonight; "on monday tonight" is not
    rf"|.*\b(?:{_LATER}(?: {_SLOT}){{1,3}}$"
    rf"|{_MERELY}{_LATER}(?: {_SLOT_TODAY}){{1,3}}$"
    rf"|{_LATER} at {CLOCK}\b|{_MERELY}{_REPEAT}$)"
    # after "in 20 minutes", a day at the very end belongs to the task
    rf"|(?!{_AFTER} ).*\b{_MERELY}{_LATER}$)"
)
# the repeats a reminder can have
_EVERY = re.compile(
    r"\b(?:(?P<all>every ?day|daily|each day|(?:every|each) single day)"
    r"|(?P<work>(?:every|each) (?:single )?weekday|(?:on )?weekdays)"
    rf"|(?:every|each) (?:single )?(?P<part>{_PARTS})"
    rf"|(?:every|each) (?:single )?(?P<wday>{_WEEKDAY})s?|(?:on )?(?P<wdays>{_WEEKDAY})s)"
    rf"(?: (?P<part2>{_PARTS}))?(?= |$)"
)
_BOUNDED = re.compile(  # a first or last day, an exception, or another moment: none can be set with a repeat
    r"\b(?:until|till|starting|beginning|except|excluding|unless|apart from|but not"
    r"|fortnight(?:ly)?|bi ?weekly|alternate|(?:once|twice|(?:two|three|four|\d) times) an?"
    r"|(?:weekly|monthly|yearly|annually)$"
    rf"|from (?:now|today|tomorrow|next|{_WEEKDAY}|{_MONTH})"
    rf"|(?:up to|through(?: to)?|during|as of|in|after|before|from) (?:the )?"
    rf"(?:{_WEEKDAY}|{_MONTH}|christmas|new year|ramadan|\d+{_ORD})"
    rf"|for (?:the )?(?:(?:next|whole|whole of the|rest of the) )?(?:(?:{_N}|few) )?(?:day|week|month|year)s?"
    rf"|(?<!for )(?<!about )(?<!of )(?:today|tonight|tomorrow|tmrw?|this {_PARTS})|{_AFTER})\b"
)
_AND_DAY = re.compile(rf" (?:to|through|and|or) (?:(?:every|each|on) )?(?:{_WEEKDAY}|{'|'.join(_HEARD)})")
WHICH_DAYS = (
    "I can set that for one day or date, or for every day, every weekday or one day of the week, "
    "so I haven't set anything."
)
SAY_FIRST = (
    "I'm not sure what should repeat, so I haven't set anything. "
    "Say the day and the time first, such as remind me every day at 8 to stretch."
)
NO_DATE = "There's no such date, so I haven't set anything."
TOO_FAR = "That's more than a year away, so I haven't set anything."
GONE = "That date has already passed, so I haven't set anything."
SKIPPED = "The clocks skip that time on that day, so I haven't set anything."
NO_REASON = "as you asked"  # a call asked for without saying what about
NO_TASK = "You didn't say what to remind you about, so I haven't set anything."
TOO_LONG = "That's too long, so I haven't set it."
WHICH_TIME = "I'm not sure which time you mean, so I haven't set anything."
PASSED = "That time has already passed today, so I haven't set anything."
NEEDS_CLOCK = "I need a clock time for that, so I haven't set anything."
_TODO = r"(?:to ?do|todo)(?: list)?"
_NOTE = re.compile(r"^(?:make a note|take a note|note down|note)(?: that)? (.+)$")
_TODO_ADD = re.compile(rf"^(?:add|put) (.+) (?:to|on) my {_TODO}$")
_TODO_WHEN = r"(?:today|tonight|tomorrow|this (?:week|weekend|month)|next (?:week|month))"
# "ok to do this week is painting the fence and calling Sam". Not "my to-do list is ...": that is a remark
_TODO_PLAN = re.compile(
    r"^(?:(?:ok|okay|so|alright|right) )*(?:my |the )?(?:to ?dos?|todos?|things to do) "
    rf"(?:for )?(?P<when>{_TODO_WHEN})(?P<is> (?:is|are))? "
    r"(?P<what>.+)$"
)
# how a remark about the list goes on: "... is too long", "... are hard to find", "... is piling up"
_TODO_REMARK = re.compile(
    r"^(?:(?:nothing|a lot|a mess|a pain|too|so|there|what|still|not|done|very|really|pretty|quite)\b"
    r"|(?:piling up|killing me|stressing me|getting (?:long|longer|worse|out of hand|to me))\b"
    r"|(?:hard|easy|difficult|impossible|long|short|full|empty|limited|crazy|insane|tough|fun|great|good|bad|fine"
    r"|ok|okay|the same|boring|amazing|interesting|confusing|overwhelming|exhausting|tiring|many|few)"
    r"(?: (?:to|for|enough|already|now|again)\b.*)?$)"
)
_TODO_COLON = re.compile(rf"\b{_TODO_WHEN}\s*[:\u2013-]", re.I)
# at a comma, or an "and" that starts another "doing ..."
_TODO_NEXT = re.compile(
    r"\s*(?:[,;]\s|\n)\s*(?:[-*\u2022]\s+)?(?:and\s+)?|\s+and\s+(?=(?!\w*thing\b)\w+ing\s)", re.I
)
# "swimming and running", but not "baking bread and pudding"
_TODO_PAIR = re.compile(r"^(\w+ing)\s+and\s+(?!\w*thing$)(\w+ing)$", re.I)
_TODO_READ = re.compile(
    rf"^(?:(?:(?:whats|what is) on|read(?: me)?) my {_TODO}(?: (?:for )?{_TODO_WHEN})?"
    rf"|what (?:do i (?:have|need)|have i got) to do {_TODO_WHEN})$"
)
_TODO_TICK = re.compile(
    rf"^(?:(?:tick|cross) off (.+?)|(?:tick|cross) (.+?) off|mark (.+?) as done)(?: (?:on|from) my {_TODO})?$"
)
_LIST = re.compile(
    r"^(?:(?:what|which|any) (?:are )?(?:my )?(?:reminders|timers|calls)|(?:do i have|have i got) any "
    r"(?:reminders|timers|calls)|list (?:my )?(?:reminders|timers|calls))(?: do i have)?$"
)
_CANCEL = re.compile(
    r"^(?:cancel|delete|clear|remove) (all )?(?:of )?(?:my |the )?(?:wake up )?((?:reminder|timer|call)s?)$"
)
_DROP = re.compile(  # one of several, by what it is about, or by that it repeats
    r"^(?:(?:please|can you|could you) )*(?:(?:cancel|delete|clear|remove|stop) (?:my |the |that )?"
    r"(?P<often>daily |weekly |repeating )?"
    r"(?P<wake>wake up )?(?P<noun>reminder|call)(?P<many>s)?(?! to action| for papers)"
    r"(?: (?:to|about|for) (?P<what>.+?))?"
    r"|(?:stop|quit) (?P<verb>reminding|calling|waking) me(?: up)?(?: (?:to|about) (?P<what2>.+?))?"
    r"|dont remind me (?:to|about) (?P<what3>.+?)(?= any ?more))"
    rf"(?P<every> {re.sub(r'[?]P<[a-z0-9]+>', '?:', _EVERY.pattern)})?(?: any ?more)?(?: please)?$"
)
_AM_PM = re.compile(r"\b([ap]) m\b")  # "8 p.m." comes out of normalise as "8 p m"
# the stored texts; what Server.hold() keeps in the same table ("Your main drive is nearly full") is neither
_TIMER_TEXT = re.compile(r"Your \d+ (?:second|minute|hour) timer is done\.")

_WMO = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "cloudy",
    45: "hazy",
    48: "foggy",
    51: "drizzling",
    53: "drizzling",
    55: "drizzling",
    61: "raining lightly",
    63: "raining",
    65: "pouring",
    80: "showery",
    81: "showery",
    82: "pouring",
    95: "thundery",
    96: "thundery",
    99: "thundery",
}


def _seconds(dur: str) -> int:
    if dur == "half an hour":
        return 1800
    return sum(
        int(n if n.isdigit() else _NUM[n]) * _UNIT[unit] + (_UNIT[unit] // 2 if half else 0)
        for n, unit, half in _PART.findall(dur)
    )


def _say(line: str) -> Action:
    """A fixed spoken answer to a request that can't be done, so no brain gets to claim it was."""
    return Action("read.calc", details={"answer": line}, summary="say why I can't")


def _after(raw: str, command: str) -> str:
    """All that `raw` has after the normalised `command`, also what normalise() drops, such as Chinese."""
    words = r"[^a-z0-9]+".join(command.split())
    m = re.search(rf"\b{words}\b[\s,:;]*", raw, re.I | re.ASCII)
    return raw[m.end() :].strip().rstrip(".!?,") if m else ""


def _original(raw: str, said: str, tail: str) -> str:
    """Find the normalised words `said` in the raw transcript, to keep its case and punctuation ("4471-B").
    `tail` is what the command has after them, so "Note that #note." finds the payload, not the "Note"
    that starts the command."""
    if not raw:
        return said
    word = lambda w: "['’]?".join(map(re.escape, w))  # noqa: E731  ("dont" was "don't")
    words = r"[^a-z0-9]+".join(map(word, said.split()))
    for m in reversed(list(re.finditer(rf"(?<![a-z0-9]){words}(?![a-z0-9])", raw, re.I))):
        start, end = m.span()  # widen to whole words, so "C++" keeps its "++"
        while start and not raw[start - 1].isspace():
            start -= 1
        while end < len(raw) and not raw[end].isspace():
            end += 1
        if normalise(raw[end:]).split() == tail.split():
            s = raw[start:end]  # strip only the utterance's own end: "Add C! to my list" keeps its "!"
            return s if raw[end:].strip() else s.rstrip(".!?,")
    return said


def _is_plan(m: re.Match, raw: str) -> bool:
    """Whether a _TODO_PLAN match lists things to do, and is not a remark about them."""
    return not _TODO_REMARK.match(m["what"]) if m["is"] else bool(_TODO_COLON.search(raw))


def _you(task: str) -> str:
    """'call my mum' -> 'call your mum', so the reminder reads back naturally."""
    swap = {"my": "your", "me": "you", "i": "you", "im": "youre", "mine": "yours", "myself": "yourself"}
    return " ".join(swap.get(w, w) for w in task.split())


# "at quarter past 5", "around 5", "just before 5", "at six": a time these rules don't read.
# Beside a day it must not be taken for part of the task, or the reminder comes at 9
_HOUR = (
    rf"(?:{CLOCK}|(?:{'|'.join(list(_NUM)[2:14])})(?: ?o ?clock)?(?: (?:am|pm|a m|p m))?)"  # one to twelve
)
_ROUGHLY = rf"(?:quarter|{_N}|half|past|to|around|about|before|after|by|until|from|at) {_HOUR}(?= |$)"
_ROUGH_FIRST = re.compile(
    rf"(?:(?:at|just|a) ){{0,2}}(?:(?:quarter|{_N}) (?:past|to)|half past|around|about|before|after|by|at) "
    rf"{_HOUR}(?= |$)"
)
_ROUGH_LAST = re.compile(rf"\b{_ROUGHLY}$")
_FIRSTS = "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth twenty".split()


def _timed(ms: list[re.Match]) -> bool:
    return any(m["clock"] or m["name"] for m in ms)


# words that open a clause: "tell sam we meet every monday" is about the meeting, not when to be reminded
_CLAUSE = re.compile(
    r"\b(?:if|that|who|which|what|when|where|why|how|whether|because|as|like|not|we|i|he|she|they|tell|ask|say)\b"
)
_ANY_CLOCK = re.compile(
    rf"\b(?:at|by|around|about|past|half|before|after|until|till|from|and|or) "
    rf"(?:at )?(?:{_HOUR}|noon|midday|midnight)(?= |$)"
)
# "run my deal coach every friday at 9": a repeat and a time side by side
_AT = rf"(?:at )?(?:{CLOCK}|(?:12 )?(?:noon|midday|midnight))(?: (?:(?:in the|at) )?{_PARTS})?"
_REGULAR = re.compile(rf"(?:\b(?P<first>{_AT}) )?{_EVERY.pattern}(?: (?P<then>{_AT}))?(?= |$)")
_NO_SUCH = re.compile(  # repeats that no schedule has
    rf"\b(?:{_REPEAT}|hourly|fortnightly|every {_N} \w+|every (?:other|second|first|last) \w+"
    rf"|(?:once|twice|{_N} times) an? \w+)(?= |$)"
)
_MORE_TIME = re.compile(  # "at 9 thirty", "at 9 at 10", "at 5 to 6"
    rf"(?:(?:at|past|to|by|around|about) )?(?:(?!an? ){_N}|noon|midday|midnight|am|pm|o ?clock)(?= |$)"
)
_WHEN_AGENTS = re.compile(
    r"(?:when (?:do|will|does) (?:all )?my agents (?:run|start|work)"
    r"|(?:which|what)(?: of my)? agents (?:run|are scheduled|have a schedule)"
    r"|(?:(?:whats|what is|what are|read|show|list|tell)(?: me)? )?my agents schedules?)"
    r"(?: by themselves| on their own| on a schedule| next)*"
)
AGENT_DAYS = (
    "My agents can run every day, every weekday or one day of the week, so I haven't set anything. "
    "Say for example: run my deal coach every Friday at 9."
)
AGENT_TIME = (
    "At what time? Say the day and the time together, such as: run my deal coach every Friday at 9. "
    "I haven't set anything."
)
# a repeat that _NOT_NOW missed, left in the task of what would come once: "every day except (sunday at 8)"
_LEFT_OVER = re.compile(
    rf"\b(?:every(?: (?:other|first|second|third|last))?"
    rf"|(?:every|each) (?:working )?(?:day|weekday|morning|afternoon|evening|night|week|{_WEEKDAY})s?"
    rf"(?: (?:except|but|other than|apart from|for {_N} \w+))?)$"
)


def _clock_reminder(n: str, base: datetime, call: bool, wake: bool, repeat: str = "") -> Action | None:
    """ "remind me [when] to [task] [when]". What says when is read off the two ends, never from inside the
    task. When it can be read two ways nothing is set, because a reminder at the wrong time is worse."""
    rest = n.removeprefix("remind me ")
    dated = lambda ms: any(m["date"] or m["word"] or m["day"] in ("tomorrow", "this") for m in ms)  # noqa: E731
    parted = lambda ms: any(m["part"] or m["wpart"] or m["word"] == "tonight" for m in ms)  # noqa: E731
    head, tail = [], []
    while (m := _WHEN.match(rest)) and not (_timed(head) and _timed([m])):
        head.append(m)
        rest = rest[m.end() :].lstrip()
    if _timed(head) and re.match(r"(?:to|past|till|or|and) \d|(?:fifteen|thirty|forty five)\b", rest):
        return _say(WHICH_TIME)  # "at 5 to 6", "at 5 or 6", "at 5 thirty"
    # "at 6 pm fry day to pay": a day name heard wrong, beside the time, must not be left in the task
    if head and re.match(rf"(?:{'|'.join(_HEARD)})\b", rest):
        return _say(WHICH_TIME)
    # "on friday the 5th", "on friday or saturday": the day is not settled
    if dated(head) and re.match(
        rf"(?:or|and|next|after next) |week\b|{_MONTH}\b|the (?:\d{{1,2}}{_ORD}|{'|'.join(_FIRSTS)})\b", rest
    ):
        return _say(WHICH_TIME)
    # "3 people are coming at 6": without "at" or "to", the first number may be the task
    loose = _timed(head) and not rest.startswith("to ") and not any(m[0].startswith("at ") for m in head)
    opened = not rest or rest.startswith(("to ", "about "))
    # a call keeps its "to", to say "I'll call you to wake you up"
    whole = rest = rest if call else rest.removeprefix("to ")
    while m := _WHEN_LAST.search(rest):
        if _timed([m]) and (_timed(tail) or not (m[0].startswith("at ") or m[AMPM])):
            if _timed(tail) and len(tail) > 1:
                return _say(WHICH_TIME)  # "come at 8 in the evening at 10"
            break
        if _ABOUT.search(rest[: m.start()].rstrip()):
            if m["date"] and not head + tail and rest[: m.start()].endswith(" by "):
                return _say(WHICH_TIME)  # "submit the form by friday": when to be reminded is not said
            # "ready for monday tonight at 8" has its day already; "for friday at 3" does not
            if _timed([*tail, m]) and not _timed(head) and not (m["date"] and dated(tail)):
                return _say(WHICH_TIME)  # "book a table for tonight at 8" says when the table is
            break
        tail.append(m)
        rest = rest[: m.start()].rstrip()
    if tail and re.search(rf"\b(?:{'|'.join(_HEARD)})$", rest):
        return _say(WHICH_TIME)  # "to pay rent fry day 6 pm"
    if tail and tail[-1]["n2"] and _SPLIT.search(f"{rest}|{tail[-1][0]}"):
        return _say(WHICH_TIME)  # "to eat 2 weeks 3 days from now", "to eat twenty two days from now"
    short = _timed(head + tail) and _SHORT_DATE.search(rest)
    # "at 9 am to book a flight for jan 5" is a task; "book a flight for jan 5 at 9 am" can be either
    settled = _timed(head) or dated(tail)
    if short and not (settled and _ABOUT.search(rest[: short.start()].rstrip())):
        return _say(WHICH_TIME)
    if _timed(tail) and (loose or not head and re.search(rf"\bat {CLOCK} and ", rest)):
        return _say(WHICH_TIME)  # "call mum at 5 and dad at 6"
    if any(m["date"] for m in head + tail) and dated(head) and dated(tail):
        return _say(WHICH_TIME)  # "on friday to call mum tomorrow"
    # with the time said first, the end says when only if it adds to it: "at 5 pm to call mum tomorrow"
    if _timed(head) and (_timed(tail) or (dated(head) and dated(tail)) or (parted(head) and not dated(tail))):
        tail, rest = [], whole
    said = head + tail
    if any(m["date"] for m in said):
        if re.search(rf"\b{_N} week$", rest):
            return _say(WHICH_TIME)  # "to pay a week on tuesday"
        if not _timed(said) and (_ROUGH_FIRST.match(rest) or _ROUGH_LAST.search(rest)):
            return _say(WHICH_TIME)
        if not (rest or call):
            return _say(NO_TASK)
    a_day = any(m["date"] or "tomorrow" in (m["word"], m["day"]) for m in said)
    if not (_timed(said) or a_day) or not (rest or call):
        return None
    if re.match(r"(?:second|sec|minute|min|hour|hr)s?\b", rest) and " at " not in n:
        return _say(NEEDS_CLOCK)  # "10 minutes before my meeting" is not 10 o'clock
    due = _due(said, base, wake)
    if _timed(head) and parted(tail):  # "at 9 to call about dinner this evening": is that when, or the task?
        if due != _due(head, base, wake):
            return _say(WHICH_TIME)
        if not any("tomorrow" in m[0] for m in tail):  # it would be read out tomorrow
            rest = whole
    if not isinstance(due, datetime):
        return due and _say(due)
    if repeat:  # `n` says "tomorrow" in its place
        first = any("tomorrow" in m[0] for m in head)
        # "every day but friday to run", "every friday at 8 through december to run"; "at 6 to tell them to
        # wash every day". A wrong repeat comes back day after day, so it takes only the clear wordings
        if (head and not (first and opened)) or (not first and _CLAUSE.search(rest)):
            return _say(SAY_FIRST)
        # "at 8 and 9", "by 5", "at eight", "call mum 8"
        if _ANY_CLOCK.search(rest) or (not _timed(said) and re.search(r"\d$", rest)):
            return _say(WHICH_TIME)
    elif _LEFT_OVER.search(rest):
        return _say(WHICH_DAYS)
    if repeat:
        when = f"{repeat_words(repeat)} at {_spoken_clock(due)}"
    elif any(m["date"] for m in said) or not _timed(said):  # read the day back, so a misheard one is noticed
        when = f"on {_spoken_date(due)} at {_spoken_clock(due)}"
    else:
        when = ("tomorrow at " if due.date() > base.date() else "at ") + _spoken_clock(due)
    return _reminder(due, rest, when, base, call, "" if _timed(said) else ", as you gave no time")


def _regular(n: str, base: datetime, raw: str) -> Action | None:
    """A schedule for one of the owner's agents, or a question about them. "Ask my data analyst why sales drop
    every monday" sets none: the repeat has to come first, or right after the agent is named."""
    if _WHEN_AGENTS.fullmatch(n):
        return Action("read.agents", summary="say when your agents run")
    if (name := agents.to_stop(n)) is not None:
        whose = agents.BY_NAME[name].title if name else "agents"
        return Action("organise.agents", name, {"on": False}, summary=f"stop running your {whose} regularly")
    if re.match(r"(?:turn|switch) on ", n) and (agent := agents.to_run(n)):
        return Action(
            "organise.agents", agent.name, {"on": True}, summary=f"run your {agent.title} regularly again"
        )
    n = re.sub(r"\bhalf past (\d{1,2})\b", r"\1:30", n)
    m = _REGULAR.search(n) or _NO_SUCH.search(n)
    if not m:
        return None
    head, tail = n[: m.start()].strip(), n[m.end() :].strip()
    agent = agents.to_run(head) if head else agents.to_run(tail) or agents.match(tail)
    if not agent:
        return None
    words = tail.split()  # after the agent, also in "every friday at 9 run my deal coach until june"
    named = next((i for i in range(len(words), 0, -1) if not head and agents.to_run(" ".join(words[:i]))), 0)
    rest = " ".join(words[named:])
    if m.re is _REGULAR and _MORE_TIME.match(rest):
        return _say(WHICH_TIME)
    more = re.match(r"(?:and|or|except|but|to|through) (?:every |on |at )?(?:\d|\w+day)", rest)
    if m.re is _NO_SUCH or more or _BOUNDED.match(rest):
        return _say(AGENT_DAYS)
    clock = m["first"] or m["then"]
    if not clock or (m["first"] and m["then"]):
        return _say(AGENT_TIME)
    side = re.search(rf"(?: (?:in the|at))? ({_PARTS})$", clock)
    part = side[1] if side else m["part"] or m["part2"]
    clock = (clock[: side.start()] if side else clock).removeprefix("at ")
    asked = f"remind me {repeat_words(_days(m)).lower()} at {clock}{f' in the {part}' if part else ''} to run"
    a = _repeating(asked.replace("in the night", "at night"), base, False, False)
    if not a or a.kind != "self.reminder":
        return _say(WHICH_TIME)
    due, days = a.details["due"].astimezone(), a.details["repeat"]
    bare = agents.to_run(f"{head} {tail}".strip())
    return Action(
        "organise.agents",
        agent.name,
        {"on": True, "days": days, "at": f"{due:%H:%M}", "request": "" if bare else hide_keys(raw or n)},
        summary=f"run your {agent.title} {repeat_words(days)} at {_spoken_clock(due)}",
    )


def _runs(r: dict) -> str:
    """ "every weekday at 8 a.m." of a schedule."""
    at = datetime.strptime(r["at"], "%H:%M")
    return f"{repeat_words(r['days'])} at {_spoken_clock(at)}"


def _days(m: re.Match) -> str:
    """The weekdays an _EVERY names, as `reminders.repeat` keeps them."""
    if m["all"] or m["part"]:
        return "0123456"
    return "01234" if m["work"] else str(_WEEKDAYS.index(m["wday"] or m["wdays"]))


def _repeating(n: str, base: datetime, call: bool, wake: bool) -> Action | None:
    """ "remind me every friday at 8 to ...": read as if it said tomorrow, so that the time means what it does
    for any one day. None if it is not a repeat that can be set."""
    if _BOUNDED.search(n):
        return None
    found = []
    if sum(m[0] != "daily" for m in _EVERY.finditer(n)) > 1:
        return None  # "to swim every monday and run every friday"
    for m in _EVERY.finditer(n):
        if _AND_DAY.match(n, m.end()):
            return None
        part = m["part"] or m["part2"]
        once = f"{n[: m.start()]}tomorrow{f' {part}' if part else ''}{n[m.end() :]}"
        if not _NOT_NOW.match(once):  # "my daily report every weekday at 5": only one of them says when
            found.append((m, once))
    if len(found) != 1 or _SPLIT_FIRST.match(found[0][1]):
        return None
    m, once = found[0]
    repeat, a = _days(m), None
    for back in (2, 9):  # days ago: if the clocks skip that time on the first one, they don't on the other
        then = (base.replace(tzinfo=None) - timedelta(days=back)).astimezone()
        with contextlib.suppress(_Skipped):
            a = _clock_reminder(once, then, call, wake, repeat)
            break
    if a and a.kind == "self.reminder":
        a.details |= {"due": turns(a.details["due"], repeat, base)[1].astimezone(), "made": base}
        if a.details["text"].count("tomorrow") != n.count("tomorrow"):
            return _say(WHICH_TIME)  # "at 5 to eat every day at 8": it was left in the task
        a.details["repeat"] = repeat
    return a


_PART_24 = {"morning": (), "afternoon": range(13, 19), "evening": range(16, 24), "night": range(18, 24)}


def _due(said: list[re.Match], base: datetime, wake: bool) -> datetime | str | None:
    """The moment these words name, or what to say when they don't name one."""
    clock = next((m for m in said if _timed([m])), None)
    dates = [m for m in said if m["date"]]
    parts = {
        m["part"] or m["wpart"] or "night" for m in said if m["part"] or m["wpart"] or m["word"] == "tonight"
    }
    tomorrow = any("tomorrow" in (m["word"], m["day"]) for m in said)
    today = any(m["word"] in ("today", "tonight") or m["day"] == "this" for m in said)
    if clock:
        hour, minute, ap = clock[AMPM - 2] or "12", clock[AMPM - 1], (clock[AMPM] or "").replace(" ", "")
        if clock["name"]:
            ap = "am" if clock["name"] == "midnight" else "pm"
    elif parts - {"morning"}:
        return NEEDS_CLOCK  # "friday evening" is not 9 in the morning
    else:
        hour, minute, ap = "9", None, "am"
    if (
        len(parts) > 1
        or len(dates) > 1
        or (dates and (tomorrow or today))
        or (tomorrow and today)
        # which end of the day?
        or ((tomorrow or dates) and clock and clock["name"] == "midnight")
        or (ap == "pm" and "morning" in parts)
        or (ap == "am" and parts & {"afternoon", "evening"})
        or (ap == "am" and "night" in parts and 5 < int(hour) < 12)
        or (not ap and "night" in parts and int(hour) in (4, 5))  # "tonight at 5"
        or (int(hour) > 12 and any(int(hour) not in _PART_24[p] for p in parts))  # "in the morning at 19:00"
    ):
        return WHICH_TIME
    small = int(hour) < 6 or int(hour) == 12
    late = "night" in parts and small and ap != "pm" or "evening" in parts and int(hour) == 12
    if late and (tomorrow or dates):
        return WHICH_TIME  # "tomorrow night at 12": that night, or the small hours of that day?
    if parts and not ap and int(hour) < 13:
        ap = "am" if late or "morning" in parts else "pm"
    if wake and not ap and int(hour) < 12:
        ap = "am"  # "wake me at 6" is never the evening

    def at(day: date | None) -> datetime | None:
        return _at(hour, minute, ap, day, base)

    if dates:
        return _on_date(dates[0], at, base, bool(clock), ap)
    due = at(base.date() + timedelta(days=1) if tomorrow else None)
    if due and today and not late and ap + hour != "am12" and due.date() > base.date():
        return PASSED
    return due


def _on_date(
    m: re.Match, at: Callable[[date], datetime | None], base: datetime, timed: bool, ap: str
) -> datetime | str | None:
    """The moment on the day or date in `m`: the next one to come."""
    today = base.date()
    if m["after"]:
        day = today + timedelta(days=2)
    elif count := m["n"] or m["n2"]:
        n = int(count) if count.isdigit() else _NUM[count]
        days = n * (7 if "week" in (m["unit"], m["unit2"]) else 1)
        if days > 366:
            return TOO_FAR
        day = today + timedelta(days=days)
    elif m["wday"]:
        wanted = _WEEKDAYS.index(m["wday"])
        day = today + timedelta(days=(wanted - today.weekday()) % 7)
        if m["rel"] == "next" and wanted > today.weekday():  # this week's, or the one after
            later = day + timedelta(days=7)
            return (
                f"Next {m['wday'].title()} could be {day.day} {day:%B} or {later.day} {later:%B}, "
                "so I haven't set anything."
            )
        if day == today:  # today's own name is a week from today, unless a later time today is said
            if timed and m["rel"] != "next" and (due := at(day)):
                if due > base:
                    return due
                if not ap and due.hour < 12 and due + timedelta(hours=12) > base:
                    return WHICH_TIME  # "friday at 7" on a Friday afternoon: tonight, or next week?
            day += timedelta(days=7)
    else:
        number = int(m["nth"] or m["dom"] or m["dom2"])
        year = m["year"] or m["year2"]
        if m["nth"]:  # the next month that has it
            months = [
                (today.year + (today.month + i - 1) // 12, (today.month + i - 1) % 12 + 1) for i in range(3)
            ]
        else:
            month = _MONTHS.index(m["month"] or m["month2"]) + 1
            # five years, so that "29 february" is found and then called too far, not made up
            months = [(y, month) for y in ([int(year)] if year else range(today.year, today.year + 5))]
        found = []
        for y, mo in months:
            with contextlib.suppress(ValueError):
                found.append(date(y, mo, number))
        if not found:
            return NO_DATE
        day = next((d for d in found if d >= today), None)
        if day is None:
            return GONE
    if (day - today).days > 366:
        return TOO_FAR
    due = at(day)
    return PASSED if due and due <= base else due


class _Skipped(Exception):
    """The clocks jump over that time on that day, as summer time starts."""


def _at(hour: str, minute: str | None, ampm: str, day: date | None, base: datetime) -> datetime | None:
    """That clock time on `day`, or with no day the next time the clock shows it."""
    h, m = int(hour), int(minute or 0)
    if h > 23 or m > 59:
        return None
    ap = (ampm or "").replace(" ", "")
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    t = base.replace(hour=h, minute=m, second=0, microsecond=0)
    if day:
        if not ap and 1 <= h <= 5 and hour[0] != "0":
            t += timedelta(hours=12)  # "tomorrow at 3" is the afternoon; "03:00" is not
        # by the wall clock: `base` has today's offset, and that day may be across a change to summer time
        wall = t.replace(year=day.year, month=day.month, day=day.day, tzinfo=None)
        t = wall.astimezone()
        if t.astimezone(UTC).astimezone().replace(tzinfo=None) != wall:  # only the trip through UTC shows it
            raise _Skipped
        return t
    either = not ap and h < 12 and hour[0] != "0"  # "7" at 3 pm means 7 pm; "07:00" does not
    while t <= base:
        t += timedelta(hours=12 if either else 24)
    return t


def _spoken_clock(t: datetime) -> str:
    if t.minute == 0 and t.hour in (0, 12):
        return "midnight" if t.hour == 0 else "noon"
    s = t.strftime("%I:%M %p").lstrip("0").replace(":00", "").lower()
    return s.replace("am", "a.m.").replace("pm", "p.m.")


def _spoken_date(t: datetime) -> str:
    return f"{t:%A}, {t.day} {t:%B}"


def spoken_when(t: datetime) -> str:
    days = (t.date() - datetime.now().astimezone().date()).days
    day = "" if days == 0 else "tomorrow " if days == 1 else f"on {_spoken_date(t)} "  # a missed one too
    return f"{day}at {_spoken_clock(t)}"


def _dot(s: str) -> str:
    return s if s.endswith(".") else s + "."


def _spoken_dur(sec: int, adjective: bool = False) -> str:
    if sec % 3600 == 0:
        n, u = sec // 3600, "hour"
    elif sec % 60 == 0:
        n, u = sec // 60, "minute"
    else:
        n, u = sec, "second"
    return f"{n} {u}{'' if n == 1 or adjective else 's'}"  # "5 minutes", but "a 5 minute timer"


MAIL_KINDS = {
    "read.email",
    "draft",
    "reply.routine",
}  # read aloud or sent only when it is surely the owner


def owners_word(a: Action) -> bool:
    """Whether this needs the owner's own word: something for the agents or a decision for Laree kept or taken
    back, a video idea taken back, or the weekly plan, the videos or a schedule of an agent turned on."""
    return (
        (a.kind == "self.note" and a.target in ("laree", "agents"))
        or a.details.get("file") in ("about.md", "profile.md")
        or (a.kind == "organise.video" and a.target in ("remove", "unbrief"))
        or (a.target in ("plan", "video") and a.details.get("on") is True)
        or _starts_agents(a)
    )


def _starts_agents(a: Action) -> bool:
    return a.kind == "organise.agents" and a.details["on"]


def for_all_agents(a: Action) -> bool:
    """Whether this changes what all agents know of the owner, or has one run by itself: like the agents, not
    from a limited phone."""
    return (
        (a.kind == "self.note" and a.target == "agents")
        or a.details.get("file") == "profile.md"
        or _starts_agents(a)
    )


def needs_key(a: Action) -> bool:
    """Whether core does this, or a repeat of it, only for the owner, as far as can be told from the words."""
    return a.kind in MAIL_KINDS or a.kind == "read.calendar" or bool(a.details.get("call")) or owners_word(a)


def match(n: str, base: datetime | None = None, raw: str = "") -> Action | None:
    """Map a normalised transcript to a skill action. `raw` is the transcript as heard, for notes."""
    base = base or datetime.now().astimezone()
    if action := _regular(n, base, raw):
        return action
    if action := agenda.match(n):
        return action
    if _TIME.match(n):
        return Action("read.time", details={"what": "time"}, summary="tell you the time")
    if _DATE.match(n):
        return Action("read.time", details={"what": "date"}, summary="tell you the date")
    for what, asked in _LAPTOP:
        if asked.match(n):
            return Action("read.laptop", details={"what": what}, summary="check the laptop")
    if m := _TIMER.match(n):
        if re.search(_FRACTION, raw):
            return _say(WHICH_TIME)  # "for 1½ hours" comes as "for 1 hours"
        sec = _seconds(m[1] or m[2])
        if sec > _LONGEST:
            return _say(TOO_LONG)
        return Action(
            "self.reminder",
            target="timer",
            details={
                "due": base + timedelta(seconds=sec),
                "made": base,
                "text": f"Your {_spoken_dur(sec, True)} timer is done.",
                "confirm": f"Okay, {_spoken_dur(sec, True)} timer, starting now.",
            },
            summary=f"start a {_spoken_dur(sec, True)} timer",
        )
    asked = _PLEASE.sub("", n)
    if asked.startswith(("remind me ", "call me ", "ring me ", "phone me ", "wake me ")):
        if _SIGN_FIRST.search(raw) or (_SIGN.search(raw) and not _DELAY_FIRST.match(asked)):
            return _say(WHICH_TIME)
        asked = _MISHEARD.sub(lambda m: _HEARD[m[0]], asked)
    if asked.startswith("remind me "):
        n = re.sub(r"(?<! say) please(?=$| to )", "", asked)
    if (m := _CALL.match(asked)) and (a := _call(m, base)):
        return a
    if a := _remind(n, base):
        return a
    if _LIST.match(n):
        return Action("read.reminders", summary="read out your reminders")
    if m := _CANCEL.match(n):
        which = m[2] if not m[1] or m[2].endswith("s") else m[2] + "s"  # singular means just the one
        return Action("organise.reminders", target=which, summary=f"cancel your {which}")
    if m := _DROP.match(n):
        noun = m["noun"] or ("call" if m["verb"] in ("calling", "waking") else "reminder")
        wake = "wake " if m["wake"] or m["verb"] == "waking" else ""
        often = _EVERY.search(m["every"] or "")
        d = {
            "noun": noun,
            "what": wake + (m["what"] or m["what2"] or m["what3"] or ""),
            "repeat": _days(often) if often else (m["often"] or "").strip(),
            "many": bool(m["many"] or not m["noun"]),  # "stop reminding me to" means every one of them
        }
        return Action("organise.reminders", target="named", details=d, summary=f"cancel that {noun}")
    if m := _TODO_ADD.match(n):
        what = _original(raw, m[1], n[m.end(1) :])
        return Action(
            "self.note", target="todo", details={"text": what}, summary=f"add {what} to your to-do list"
        )
    if (m := _TODO_PLAN.match(n)) and "?" not in raw and _is_plan(m, raw):
        said = [x.strip() for x in _TODO_NEXT.split(_original(raw, m["what"], "")) if x.strip()]
        said = [y for x in said for y in _TODO_PAIR.sub(r"\1\n\2", x).split("\n")]
        dated = re.compile(rf"\b{m['when']}\b")
        items = [x if dated.search(normalise(x)) else f"{x} {m['when']}" for x in said]
        return Action(
            "self.note",
            target="todo",
            details={"text": "\n".join(items)},
            summary=f"add {' and '.join(items)} to your to-do list",
        )
    if _TODO_READ.match(n):
        return Action("read.notes", target="todo", summary="read out your to-do list")
    if m := _TODO_TICK.match(n):
        what = m[1] or m[2] or m[3]
        return Action("organise.notes", target="tick", details={"what": what}, summary=f"tick off {what}")
    if m := agents.for_profile(n):
        # only "that" is left of "that" and a name in Chinese
        what = _after(raw, n if m[1] == "that" else n[: m.start(1)])
        if not what and m[1] == "that":
            return _say("Say it in one go, like: tell my agents that I live in Singapore.")
        what = what or m[1]
        return Action("self.note", target="agents", details={"text": what}, summary="tell your agents that")
    if m := laree.to_keep(n):
        what = _original(raw, m[1], n[m.end(1) :])
        return Action("self.note", target="laree", details={"text": what}, summary="keep that for Laree")
    if m := _NOTE.match(n):
        what = _original(raw, m[1], n[m.end(1) :])
        return Action("self.note", target="note", details={"text": what}, summary="make a note")
    if _SEARCH_MINE.match(n):
        return _say(CANT_SEARCH)
    if m := _SEARCH.match(n):
        return Action("read.web", target=m[1], summary=f"search the web for {m[1]}")
    if _WEATHER.search(n) and not _HARDWARE.search(n) and len(n.split()) <= 12:
        place = _WEATHER_IN.search(n)
        days = _WEATHER_DAY.findall(n)  # "" for one the forecast does not cover
        day = "" if not days else "tomorrow" if all(days) else "later"
        asked = {"place": place[1] if place else "", "day": day}
        return Action("read.weather", details=asked, summary="check the weather")
    if (answer := small.calc(raw or n)) is not None:
        return Action("read.calc", details={"answer": answer}, summary="work out a sum")
    if m := _DICE.match(n):
        count = small.WORDS.get(m[1] or "a") or int(m[1])
        return Action("read.random", target="dice", details={"count": count}, summary="roll the dice")
    if _COIN.match(n):
        return Action("read.random", target="coin", summary="flip a coin")
    if m := _NUMBER.match(n):
        low, high = (int(m[1]), int(m[2])) if m[1] else (1, 100)
        return Action(
            "read.random", target="number", details={"low": low, "high": high}, summary="pick a number"
        )
    if _NEWS.match(n):
        return Action("read.news", summary="read you the headlines")
    if _NOTES_READ.match(n):
        return Action("read.notes", target="note", summary="read out your notes")
    if _HELP.match(n):
        return Action("read.help", summary="say what I can do")
    if action := outreach.match(n):
        return action
    if _MAIL.match(n) or _MAIL_LOOSE.match(n):
        return Action("read.email", target="inbox", summary="look at your new email")
    if _MAIL_DRAFT.match(n):
        return Action("draft", target="drafts", summary="write reply drafts to your new email")
    if _BRIEF.match(n):
        return Action("read.brief", details={"asked": True}, summary="give you your brief")
    if _EVENING.match(n):
        return Action("read.brief", target="evening", summary="check in with you")
    if m := _SWITCH.match(n):
        what = (
            "brief"
            if m[2]
            else "checkin"
            if m[3]
            else "plan"
            if m[4]
            else "video"
            if m[5]
            else "dim"
            if m[6]
            else "warnings"
        )
        return Action(
            "organise.brief",
            target=what,
            details={"on": m[1] == "on"},
            summary=f"turn the {_SWITCHES[what]} {m[1]}",
        )
    if _NO_VIDEOS.match(n):
        return Action("organise.brief", target="video", details={"on": False}, summary="stop making videos")
    return None


def _call(m: re.Match, base: datetime) -> Action | None:
    """ "call me at 7", "wake me up at 6 30": the words after "call me" are read as a reminder's are."""
    rest = re.sub(r"\bhalf past (\d{1,2})\b", r"\1:30", m["rest"].removesuffix(" please"))  # for _WHEN below
    if not (_WHEN.match(rest) or re.match(rf"{_AFTER}|{_LATER}|(?:to|about) ", rest)):
        return None
    wake = bool(m["wake"])
    a = _remind(f"remind me {rest}", base, call=True, wake=wake)
    if wake and a and a.details.get("text") == f"Call: {NO_REASON}.":
        a = _remind(f"remind me {rest} to wake me up", base, call=True, wake=True)
    return a or (_say(NEEDS_CLOCK) if _WHEN.fullmatch(rest) else None)  # "call me tonight"


def _remind(n: str, base: datetime, call: bool = False, wake: bool = False) -> Action | None:
    n = re.sub(r"\bhalf past (\d{1,2})\b", r"\1:30", n)
    if _NOT_NOW.match(n):
        return _repeating(n, base, call, wake) or _say(WHICH_DAYS)
    if _SPLIT_FIRST.match(n):
        return _say(WHICH_TIME)
    if (m := _IN.match(n)) or (m := _IN_END.match(n)):
        if m.re is _IN:
            sec, task = _seconds(m[1] or m[2]), m[3] or ""
        else:
            sec, task = _seconds(m[2] or m[3]), m[1]
            # "at 5 to check the oven in 10 minutes", "to eat on friday in 10 minutes"
            first = _WHEN.match(task.removeprefix("to "))
            last = _WHEN_LAST.search(task)
            if (first and (first["date"] or _timed([first]))) or (
                last and last["date"] and not _ABOUT.search(task[: last.start()].rstrip())
            ):
                return _say(WHICH_TIME)
            # "1.5 hours from now" comes as "1 5 hours from now"; "chapter 3 ten minutes from now" is clear
            if m[3] and _SPLIT.search(f"{task}|{m[3]}"):
                return _say(WHICH_TIME)
        if m.re is _IN and (
            re.match(rf"(?!(?:one to one|an? to)\b)(?:and )?{_N} to\b", task)
            or (re.search(r"h(?:ou)?rs?$", m[1] or m[2]) and _MINUTES.match(task))
        ):
            return _say(WHICH_TIME)  # "in 1 hour 30 to call mum", "in 1 hour and 30 call mum"
        if m.re is _IN and (first := _WHEN.match(task)) and first["date"]:
            return _say(WHICH_TIME)  # "in 20 minutes on friday to eat"
        if sec > _LONGEST:
            return _say(TOO_LONG)
        if task or call:
            if not call:
                task = task.removeprefix("to ")
            return _reminder(base + timedelta(seconds=sec), task, f"in {_spoken_dur(sec)}", base, call)
    if re.match(rf"remind me (?!{_QUESTION})", n):
        try:
            return _clock_reminder(n, base, call, wake)
        except _Skipped:
            return _say(SKIPPED)
    return None


def _reminder(
    due: datetime, task: str, when: str, made: datetime, call: bool = False, note: str = ""
) -> Action | None:
    task = _you(task.strip())
    if call:
        if task and not task.startswith(("to ", "about ")):
            return None
        return Action(
            "self.reminder",
            target="call",
            details={
                "due": due,
                "made": made,
                "call": True,
                "text": _dot(f"Call: {task or NO_REASON}"),
                "confirm": _dot(f"Okay, I'll call you {when} {task}".rstrip() + note),
            },
            summary=f"call you {when} {task}".rstrip(),
        )
    return Action(
        "self.reminder",
        target="reminder",
        details={
            "due": due,
            "made": made,
            "text": _dot(f"Reminder: {task}"),
            "confirm": _dot(f"Okay, I'll remind you to {task} {when}{note}"),
        },
        summary=f"remind you to {task} {when}",
    )


Think = Callable[[str, str], Awaitable[str | None]]


def _material(x: Letter) -> str:
    return f"From: {x.sender}\nSubject: {x.subject}\n\n{x.body}"


class Skills:
    def __init__(self, s: Settings, conn: sqlite3.Connection, summarise: Think, write: Think | None = None):
        self.s, self.conn, self.summarise, self.write = s, conn, summarise, write
        self._drafting = asyncio.Lock()
        self._outreach_lock = asyncio.Lock()
        self._outreach_clock: Callable[[], date] = date.today
        self.laree = laree.Laree(s)
        # (agent, kind) -> (when, what was read)
        self.for_agents: dict[tuple[str, str], tuple[float, str]] = {}

    def register(self, gate: Gate) -> None:
        self.gate = gate
        gate.register("read.time", self.time)
        gate.register("read.laptop", self.check_laptop)
        gate.register("read.weather", self.weather)
        gate.register("read.web", self.search)
        gate.register("self.reminder", self.add_reminder)
        gate.register("read.reminders", self.list_reminders)
        gate.register("organise.reminders", self.cancel_reminders)
        gate.register("self.note", self.add_note)
        gate.register("read.notes", self.read_todo)
        gate.register("organise.notes", self.change_notes)
        gate.register("read.brief", self.read_brief)
        gate.register("organise.brief", self.switch)
        gate.register("organise.agents", self.schedule_agents)
        gate.register("read.agents", self.list_schedules)
        gate.register("organise.video", self.change_video)
        gate.register("read.calc", self.calc)
        gate.register("read.random", self.random)
        gate.register("read.news", self.news)
        gate.register("read.help", self.help)
        gate.register("read.email", self.read_mail)
        gate.register("draft", self.draft_replies)
        gate.register("reply.routine", self.send_laree_followup)
        secret = self.s.google_calendar_ics_url
        address = secret.get_secret_value().strip() if secret else ""
        gate.register("read.calendar", functools.partial(self.read_calendar, address))

    async def time(self, a: Action) -> str:
        t = datetime.now().astimezone()
        if a.details.get("what") == "date":
            return f"It's {t:%A}, {t.day} {t:%B}."
        return _dot(f"It's {_spoken_clock(t)}")

    async def check_laptop(self, a: Action) -> str:
        return laptop.read(a.details["what"])

    async def weather(self, a: Action) -> str:
        place, home = a.details.get("place", ""), normalise(self.s.ahmad_place)
        tomorrow = a.details.get("day") == "tomorrow"
        if a.details.get("day") == "later" or (place not in home and home not in place):
            return f"I only have today's and tomorrow's weather in {self.s.ahmad_place}."
        params = {
            "latitude": self.s.ahmad_lat,
            "longitude": self.s.ahmad_lon,
            "timezone": "auto",
            "forecast_days": 2,
            "current": "temperature_2m,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        }
        try:
            async with httpx.AsyncClient() as c:
                r = await c.get("https://api.open-meteo.com/v1/forecast", params=params, timeout=5)
                r.raise_for_status()
                d = r.json()
            cur, day = d["current"], d["daily"]
            high = round(day["temperature_2m_max"][tomorrow])
            rain = day["precipitation_probability_max"][tomorrow]
            if tomorrow:
                where = self.s.ahmad_place
                return f"Tomorrow's high in {where} is {high}, with a {rain} percent chance of rain."
            desc = _WMO.get(int(cur["weather_code"]), "a bit mixed")
            return (
                f"It's {round(cur['temperature_2m'])} degrees and {desc} in {self.s.ahmad_place}. "
                f"Today's high is {high}, with a {rain} percent chance of rain."
            )
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            return NO_WEATHER

    async def read_brief(self, a: Action) -> str:
        """The day in a few sentences, from what Ahmad already keeps: the date, weather, reminders, to-dos.
        `target` "evening" makes it the check-in: no weather, and a nudge to set up tomorrow."""
        t = datetime.now().astimezone()
        evening = a.target == "evening"
        hello = "Good morning" if t.hour < 12 else "Good afternoon" if t.hour < 18 else "Good evening"
        parts = [f"{hello}. Quick check-in." if evening else f"{hello}. It's {t:%A}, {t.day} {t:%B}."]
        if not evening and (weather := await self.weather(a)) != NO_WEATHER:
            parts.append(weather)
        # only when asked for: the brief that arrives on its own never looks at mail
        if a.details.get("asked") and not evening and (people := await self.mail_count()):
            parts.append(f"You've got {people} new email{'s' if people > 1 else ''} from people.")
        _, failing, unsure = ("", [], []) if evening else await self.laree.look()
        if unsure:
            parts.append(f"For Laree, I couldn't check {' and '.join(unsure)}.")
        if failing:
            parts.append(f"Laree needs a look: {' and '.join(failing)} {FAILING[len(failing) > 1]} working.")
        if rows := self.pending():
            due = datetime.fromisoformat(rows[0]["due"]).astimezone()
            many = f"{len(rows)} reminders" if len(rows) > 1 else "one reminder"
            parts.append(f"You've got {many} coming up, the first {spoken_when(due)}.")
        try:
            todo = sum(x.startswith("- [ ] ") for x in self._lines(self._file("todo.md")))
        except Failed:
            todo = 0
        if todo:
            parts.append(f"There {'are' if todo > 1 else 'is'} {todo} open on your to-do list.")
        if evening:
            parts.append("Tell me if you want a reminder set for tomorrow.")
        return " ".join(parts)

    def mailbox(self) -> Mail:
        password = self.s.gmail_app_password
        if not (self.s.gmail_address and password):
            raise Failed(NO_MAIL)
        return Mail(self.s.gmail_address, password.get_secret_value())

    def outreach_configured(self) -> bool:
        if not (self.s.laree_mail_address and self.s.laree_mail_password and self.s.laree_outreach_coaches):
            return False
        try:
            outreach.parse_coaches(self.s.laree_outreach_coaches.get_secret_value())
        except outreach.OutreachError:
            return False
        return True

    def outreach_box(self) -> outreach.Outreach:
        password = self.s.laree_mail_password
        raw_coaches = self.s.laree_outreach_coaches
        if not (self.s.laree_mail_address and password and raw_coaches):
            raise Failed(NO_LAREE_MAIL)
        try:
            coaches = outreach.parse_coaches(raw_coaches.get_secret_value())
        except outreach.OutreachError as e:
            raise Failed(str(e)) from None
        return outreach.Outreach(self.s.laree_mail_address, password.get_secret_value(), coaches)

    def _record_outreach_seen(self, statuses: list[outreach.CoachStatus]) -> int:
        old = set(json.loads(get_state(self.conn, "laree.outreach.seen", "[]")))
        current = {r.key for st in statuses for r in st.received}
        new_count = len(current - old)
        if current != old:
            set_state(self.conn, "laree.outreach.seen", json.dumps(sorted(current | old)[-200:]))
        if statuses and all(st.settled for st in statuses):
            set_state(self.conn, "laree.outreach.settled", "1")
        return new_count

    async def check_laree_outreach(self) -> str:
        box = self.outreach_box()
        async with self._outreach_lock:
            try:
                statuses = await asyncio.to_thread(box.check)
            except outreach.OutreachError as e:
                raise Failed(str(e)) from None
            self._record_outreach_seen(statuses)
        return outreach.speak_status(statuses)

    async def check_laree_outreach_auto(self, t: datetime) -> str | None:
        if (
            not self.outreach_configured()
            or get_state(self.conn, "laree.outreach.off") == "1"
            or is_halted(self.conn)
        ):
            return None
        all_settled = get_state(self.conn, "laree.outreach.settled") == "1"
        last = get_state(self.conn, "laree.outreach.last")
        tried = get_state(self.conn, "laree.outreach.tried")
        if not outreach.check_due(last, tried, t, all_settled):
            return None
        set_state(self.conn, "laree.outreach.tried", t.isoformat())
        async with self._outreach_lock:
            if is_halted(self.conn):
                return None
            try:
                statuses = await asyncio.to_thread(self.outreach_box().check)
            except (Failed, outreach.OutreachError):
                return None
            new_count = self._record_outreach_seen(statuses)
            set_state(self.conn, "laree.outreach.last", t.date().isoformat())
        if new_count:
            noun = "reply or bounce" if new_count == 1 else "replies or bounces"
            return (
                f"You have {new_count} new {noun} on your Laree coach outreach. "
                "Press the key and ask me about coach replies."
            )
        return None

    async def send_laree_followup(self, a: Action) -> str:
        if not (
            a.target == outreach.TARGET
            and a.details.get("approved_contact") is True
            and a.details.get("approved_template") is True
        ):
            raise Failed("I only send the approved Laree follow-up to the configured coaches.")
        box = self.outreach_box()
        async with self._outreach_lock:
            sent_before = set(json.loads(get_state(self.conn, "laree.outreach.sent", "[]")))
            stop = threading.Event()
            sent_now: list[str] = []
            work = asyncio.ensure_future(
                asyncio.to_thread(
                    box.send_followups,
                    sent_before,
                    today=self._outreach_clock(),
                    halted=stop.is_set,
                    on_sent=sent_now.append,
                )
            )
            try:
                sent, skipped, stopped = await asyncio.shield(work)
            except asyncio.CancelledError:
                stop.set()
                while not work.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait({work})
                raise
            except outreach.OutreachError as e:
                raise Failed(str(e)) from None
            finally:
                if sent_now:
                    all_sent = sorted(sent_before | set(sent_now))
                    set_state(self.conn, "laree.outreach.sent", json.dumps(all_sent))
            if not stopped:
                set_state(self.conn, "laree.outreach.followup_done", "1")
        return outreach.speak_sent(sent, skipped, stopped, box.coaches)

    async def save_agent_drafts(self, a: Action) -> str:
        """Save unsent reply drafts produced by one of the owner's agents into Gmail's Drafts folder."""
        raw = a.details.get("drafts") or []
        if not raw:
            return ""
        mail = self.mailbox()
        pairs = []
        for i, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            to = str(item.get("to") or "").strip()
            subject = str(item.get("subject") or "").strip()
            body = hide_keys(str(item.get("body") or "").strip())
            if not (to and body) or hide_keys(to) != to:
                continue
            pairs.append((Letter(uid=f"agent-{i}", sender="", address=to, subject=subject), body))
        if not pairs:
            return ""
        async with self._drafting:
            try:
                saved, _, stopped = await asyncio.to_thread(mail.save_drafts, pairs)
            except MailError as e:
                raise Failed(str(e)) from None
        n = len(saved)
        if not n:
            if stopped:
                return "Gmail stopped answering, so the reply drafts are only in the written piece."
            return "I couldn't save the reply drafts in Gmail."
        noun = "draft" if n == 1 else "drafts"
        msg = f"Saved {n} unsent reply {noun} in Gmail."
        if stopped:
            msg += " Saving stopped early, so the rest are only in the written piece."
        return msg

    async def mail_count(self) -> int | None:
        """New mails from people, for the brief. None when there is no Gmail or it won't answer."""
        try:
            return (await asyncio.wait_for(asyncio.to_thread(self.mailbox().inbox, 0), MAIL_WAIT))[0]
        except (Failed, MailError, TimeoutError):
            return None

    async def read_mail(self, a: Action) -> str:
        """Who has written, and what about: senders and subjects only, never what the mails say. For an agent
        the mails are only laid ready."""
        if a.target == outreach.TARGET:
            return await self.check_laree_outreach()
        if a.target == FOR_AGENTS:
            days, limit = a.details["days"], a.details["limit"]
            try:
                mails, more = await asyncio.to_thread(self.mailbox().recent, days, limit)
            except MailError as e:
                raise Failed(str(e)) from None
            head = f"Mail from people and mail the owner sent, of the last {days} days."
            if more:
                head += (
                    f" Only the newest {limit} of each: there is older mail you have not seen, so say that."
                )
            return self._ready(a, "\n\n---\n".join([head, *mails]))
        try:
            count, more, letters = await asyncio.to_thread(self.mailbox().inbox, MAIL_LISTED)
        except MailError as e:
            raise Failed(str(e)) from None
        if not count:
            return "Nothing new from people."
        many = f"{'at least ' if more else ''}{count} new email{'s' if count > 1 else ''}"
        said = ". ".join(f"{x.sender}, about {x.subject.rstrip('?!. ')}" for x in letters)
        return _dot(f"You have {many} from people. The newest: {said}")

    async def read_calendar(self, address: str, a: Action) -> str:
        if a.target != FOR_AGENTS:
            return await agenda.answer(address, a)
        days = [await agenda.answer(address, Action(a.kind, target=day)) for day in ("today", "tomorrow")]
        return self._ready(a, "\n".join(days))

    def _ready(self, a: Action, text: str) -> str:
        agent = a.details["agent"]
        self.for_agents[agent, a.kind] = (time.monotonic(), text)
        if self._on_hold(agent):  # its regular run goes on by itself
            return f"Okay, your {agents.BY_NAME[agent].title} carries on now."
        return AGENT_READY

    def forget(self, agent: str) -> None:
        """What was read for an agent's regular run is not for its next one."""
        for key in [k for k in self.for_agents if k[0] == agent]:
            del self.for_agents[key]

    def _on_hold(self, agent: str) -> bool:
        return any(r["waiting"] for r in schedules.rows(self.conn, agent))

    def allowed(self, agent: str, kind: str) -> str:
        """What the owner's yes had read for this one agent, for ten minutes, or longer while its
        regular run waits for another yes."""
        when, text = self.for_agents.get((agent, kind), (float("-inf"), ""))
        if text and time.monotonic() - when < (HOLD if self._on_hold(agent) else 600):
            return text
        self.for_agents.pop((agent, kind), None)
        return ""

    async def draft_replies(self, a: Action) -> str:
        """Reply drafts to the newest mails from people, saved unsent in Gmail. The mails go to an online
        model as plain text it is told not to obey, and only because the owner asked for drafts."""
        if a.target == FOR_AGENTS:
            return await self.save_agent_drafts(a)
        if self.write is None:
            raise Failed("I can't write drafts right now.")
        mail = self.mailbox()
        async with self._drafting:  # a second request waits, then sees what this one saved
            done = json.loads(get_state(self.conn, "mail.drafted", "[]"))
            try:
                _, _, letters = await asyncio.to_thread(mail.inbox, DRAFTS_MAX, True, frozenset(done))
                # a mail with no text to answer (a picture, a PDF) is marked as done too, or it would take
                # one of the newest five places on every run
                blank = [x.key for x in letters if not x.body]
                drafts = []
                for x in letters:
                    if not x.body:
                        continue
                    reply = await self.write("Write the owner's reply to this email.", _material(x))
                    if reply and reply.strip():
                        drafts.append((x, reply.strip()[:DRAFT_LEFT]))

                async def save() -> tuple[list[str], list[str], bool]:
                    if is_halted(self.conn):  # "stop" came between the last draft and here
                        raise asyncio.CancelledError
                    kept, unwritable, stopped = (
                        await asyncio.to_thread(mail.save_drafts, drafts) if drafts else ([], [], False)
                    )
                    note = (done + blank + kept + unwritable)[-DRAFTED_KEPT:]
                    set_state(self.conn, "mail.drafted", json.dumps(note))
                    return kept, unwritable, stopped

                saving = asyncio.ensure_future(save())
                try:
                    kept, unwritable, stopped = await asyncio.shield(saving)
                except asyncio.CancelledError:  # "stop": Gmail is still saving, so keep the lock until noted
                    while not saving.done():
                        with contextlib.suppress(asyncio.CancelledError):  # "stop" said again
                            await asyncio.wait({saving})
                    raise
            except MailError as e:
                raise Failed(str(e)) from None
        saved = len(kept)
        if not saved:
            if stopped:
                return "Gmail stopped answering me, so I couldn't save any drafts. Ask me again in a bit."
            if any(x.body for x in letters):
                return "I couldn't write any drafts just now."
            return "Nothing new from people to answer."
        then = "Read {} there and press send yourself. I haven't sent anything.".format(
            "them" if saved > 1 else "it"
        )
        if stopped:  # the ones saved are marked as done above, so asking again drafts only the rest
            return (
                f"I've saved {saved} of {len(drafts)} drafts in your Gmail, and then saving stopped early "
                f"because Gmail stopped answering me. Ask me again for the rest. {then}"
            )
        return f"Done. I've saved {saved} draft{'s' if saved > 1 else ''} in your Gmail. {then}"

    async def change_video(self, a: Action) -> str:
        """Add an angle to the video brief (the owner said yes to it), or take it out for "undo that"."""
        if a.target in ("brief", "unbrief"):
            return self.change_brief(a)
        angle, add = a.details["angle"], a.target == "add"
        try:
            videos.change_angle(self.s, angle, add, a.details.get("brief"))
        except studio.Failed as e:
            if not add:  # said, not raised: a failed undo would stay the next one, and hide those before it
                return f"I've left your video brief as it is: {e}."
            raise Failed(f"I couldn't change your video brief: {e}.") from None
        except (OSError, UnicodeError):
            raise Failed("I couldn't write to your video brief, so nothing's changed.") from None
        if not add:
            return "Okay, taken out of your video ideas."
        undo = Action(
            "organise.video",
            target="remove",
            details={"angle": angle, "brief": a.details.get("brief")},
            summary="take that idea out",
        )
        journal(self.conn, undo)
        return "Okay, it's in your video ideas. A coming video will try it."

    def change_brief(self, a: Action) -> str:
        """Start making videos from a new brief (the owner said yes to it), or go back for "undo that"."""
        new, old, undoing = a.details["new"], a.details["old"], a.target == "unbrief"
        off = get_state(self.conn, "video.off") == "1"
        try:
            videos.save_brief(self.s, new, old)
        except studio.Failed as e:
            if undoing:
                return f"I've left your video brief as it is: {e}."
            raise Failed(f"I haven't changed your video brief: {e}. Ask me for the videos again.") from None
        except (OSError, UnicodeError):
            raise Failed("I couldn't write to your video brief, so nothing's changed.") from None
        # undoing never starts videos that were off before, or that the owner has stopped since
        stay = undoing and (new is None or off or a.details["off"])
        set_state(self.conn, "video.off", "1" if stay else "0")
        if undoing:
            return (
                "Okay, I've stopped making videos." if new is None else "Okay, your old video brief is back."
            )
        journal(
            self.conn,
            Action(
                "organise.video",
                "unbrief",
                {"new": old, "old": new, "off": off},
                summary="take that brief back",
            ),
        )
        return (
            "Okay, I'm on it. I start within ten minutes, make one after the other and text you each link. "
            "Say stop making videos when you've had enough."
        )

    async def switch(self, a: Action) -> str:
        on = a.details["on"]
        set_state(self.conn, f"{a.target}.off", "0" if on else "1")
        return f"Okay, the {_SWITCHES[a.target]} {'is on' if on else 'is off'}."

    async def schedule_agents(self, a: Action) -> str:
        """Have an agent run by itself, or stop that. `a.target` "" is all of them, only to turn them off."""
        d, t = a.details, datetime.now().astimezone()
        before = schedules.rows(self.conn, a.target)
        title, run = (agents.BY_NAME[a.target].title, "runs") if a.target else ("agents", "run")

        def let_go() -> None:  # a run that waits for a yes ends with the schedule it had
            for r in before:
                if r["waiting"]:
                    self.gate.drop(r["waiting"])
                    self.forget(r["agent"])

        if "before" in d:  # "undo that"
            let_go()
            for r in d["before"]:
                schedules.put(self.conn, r["agent"], r["days"], r["at"], r["request"], t)
                if r["off"]:
                    schedules.switch(self.conn, r["agent"], False, t)
            if not d["before"]:
                schedules.remove(self.conn, a.target)
            return f"Okay, your {title} {run} as before."
        if d["on"] and "at" in d:
            let_go()
            schedules.put(self.conn, a.target, d["days"], d["at"], d["request"], t)
        elif d["on"] and not before:
            raise Failed(f"When? Say for example: run my {title} every weekday at 8.")
        elif any(r["off"] == d["on"] for r in before):
            let_go()
            schedules.switch(self.conn, a.target, d["on"], t)
        else:
            often = _runs(before[0]) if d["on"] else "only when you ask"
            return _dot(f"Your {title} already {run} {often}")
        undo = {"before": before, "on": any(not r["off"] for r in before)}
        journal(self.conn, Action("organise.agents", a.target, undo, summary="put that schedule back"))
        if not d["on"]:
            return f"Okay, your {title} {run} only when you ask."
        return _dot(f"Okay, your {title} runs {_runs(schedules.rows(self.conn, a.target)[0])}")

    async def list_schedules(self, a: Action) -> str:
        on = [r for r in schedules.rows(self.conn) if not r["off"]]
        if not on:
            return "None of your agents run by themselves."
        said = [f"your {agents.BY_NAME[r['agent']].title} {_runs(r)}" for r in on]
        return _dot(f"These run by themselves: {', '.join(said)}")

    async def search(self, a: Action) -> str:
        try:
            async with httpx.AsyncClient() as c:
                r = await c.get(
                    f"{self.s.ahmad_searxng_url}/search", params={"q": a.target, "format": "json"}, timeout=8
                )
                r.raise_for_status()
                results = r.json().get("results", [])[:5]
        except (httpx.HTTPError, ValueError):
            return "My search isn't working right now."
        if not results:
            return f"I couldn't find anything for {a.target}."
        sources = "\n".join(
            f"[{urlparse(x.get('url', '')).netloc.removeprefix('www.')}] {x.get('title', '')}: "
            f"{x.get('content', '')[:300]}"
            for x in results
        )
        answer = await self.summarise(a.target, sources)
        if answer:
            return answer
        top = results[0]
        return (
            f"The top result is {top.get('title', 'untitled')}, from "
            f"{urlparse(top.get('url', '')).netloc.removeprefix('www.')}."
        )

    async def add_reminder(self, a: Action) -> str:
        due: datetime = a.details["due"]
        repeat = a.details.get("repeat", "")
        if repeat and due <= datetime.now(UTC):
            due = turns(due, repeat, datetime.now(UTC))[1]
        if due <= datetime.now(UTC):  # an approval that sat past the time asked for
            raise Failed(
                f"That was due {spoken_when(due.astimezone())}, which has passed, so I haven't set it."
            )
        call = bool(a.details.get("call"))
        if call:
            from ahmad.core import callctl  # here: callctl imports the assistant, which imports this file
            from ahmad.texting import CANT_CALL

            if not callctl.can_answer(self.s):
                raise Failed(f"{CANT_CALL} I haven't set anything.")
        said = a.details["confirm"]
        # approved a while after it was asked for: "in 5 minutes" would be wrong now
        if not repeat and datetime.now(UTC) - a.details.get("made", due) > timedelta(minutes=1):
            t = due.astimezone()
            day = "" if t.date() == datetime.now().astimezone().date() else f" on {_spoken_date(t)}"
            said = _dot(f"Okay, it's set for {_spoken_clock(t)}{day}")
        cur = self.conn.execute(
            "INSERT INTO reminders(due, text, created, call, repeat) VALUES (?,?,?,?,?)",
            (due.astimezone(UTC).isoformat(timespec="seconds"), a.details["text"], now(), call, repeat),
        )
        undo = Action(
            "organise.reminders", target="one", details={"id": cur.lastrowid}, summary="cancel that reminder"
        )
        journal(self.conn, undo)
        return said

    def pending(self) -> list[sqlite3.Row]:
        """Reminders and timers still to come, without the answers held in the same table."""
        rows = self.conn.execute(
            "SELECT * FROM reminders WHERE delivered IS NULL AND cancelled IS NULL AND call<2 ORDER BY due"
        ).fetchall()
        kept = ("Reminder: ", "Call: ")
        return [r for r in rows if r["text"].startswith(kept) or _TIMER_TEXT.fullmatch(r["text"])]

    async def list_reminders(self, a: Action) -> str:
        rows = self.pending()
        if not rows:
            return "You've got nothing coming up."
        return self._listed(rows)

    def lists(self) -> dict[str, str]:
        """The reminders, to-dos and notes, for one of the owner's agents."""
        found = {"Reminders": "\n".join(f"- {self._item(r)}" for r in self.pending())}
        for title, name in (("Open to-dos", "todo.md"), ("The owner's notes, the newest last", "notes.md")):
            try:
                lines = [
                    x for x in self._lines(self._file(name)) if name != "todo.md" or x.startswith("- [ ] ")
                ]
            except Failed as e:
                found[title] = f"Not available: {e}"
                continue
            left = [f"({len(lines) - 100} older ones are left out.)"] if len(lines) > 100 else []
            found[title] = "\n".join([*left, *lines[-100:]])
        return found

    def _listed(self, rows: list[sqlite3.Row]) -> str:
        items = [self._item(r) for r in rows[:5]]
        head = f"You've got {len(rows)}: " if len(rows) > 1 else "You've got one: "
        return _dot(head + ", then ".join(items))

    @staticmethod
    def _item(r: sqlite3.Row) -> str:
        what = r["text"].removeprefix("Reminder: ").rstrip(".")
        if r["call"]:
            about = what.removeprefix("Call: ")
            what = "a call" if about == NO_REASON else f"a call {about}"
        elif what.startswith("Your "):
            what = "a timer"
        return f"{what} {Skills._comes(r)}"

    @staticmethod
    def _comes(r: sqlite3.Row) -> str:
        due = datetime.fromisoformat(r["due"]).astimezone()
        often = repeat_words(r["repeat"])
        return f"{often} at {_spoken_clock(due)}" if often else spoken_when(due)

    async def cancel_reminders(self, a: Action) -> str:
        if a.target == "one":  # from "undo that"
            n = self.conn.execute(
                "UPDATE reminders SET cancelled=? WHERE id=? AND delivered IS NULL AND cancelled IS NULL"
                " AND call<2",
                (now(), a.details["id"]),
            ).rowcount
            return (
                "Okay, I've cancelled that reminder."
                if n
                else "That one's already gone off, so I can't undo it."
            )
        if a.target == "back":  # undoing a cancel: only those rows, and only while still to come
            n = 0
            for i in a.details["ids"]:
                r = self.conn.execute("SELECT due, repeat FROM reminders WHERE id=?", (i,)).fetchone()
                due = r["due"]
                if r["repeat"] and due <= now():  # its time passed meanwhile: it is back from the next one
                    due = turns(datetime.fromisoformat(due), r["repeat"], datetime.now(UTC))[1]
                    due = due.isoformat(timespec="seconds")
                n += self.conn.execute(
                    "UPDATE reminders SET cancelled=NULL, due=? WHERE id=? AND cancelled IS NOT NULL"
                    " AND delivered IS NULL AND ? > ?",
                    (due, i, due, now()),
                ).rowcount
            return (
                f"Okay, I've brought back {n}." if n else "Their time has passed, so I can't bring them back."
            )
        rows = self.pending()
        if a.target == "named":
            d, common = a.details, {"my", "your", "the", "a", "an"}
            which = "{} I haven't cancelled any. Tell me what the one to cancel is about."
            said = _AM_PM.sub(r"\1m", _you(d["what"])).split()
            words = set(said)

            def about(r: sqlite3.Row) -> set[str]:
                return set(normalise(r["text"].partition(": ")[2]).split())

            def fits(r: sqlite3.Row) -> bool:
                """Its text has the words, or those up to the time it comes at, said as he lists it."""
                if words - common <= about(r):
                    return True
                comes = f" {_AM_PM.sub(r'\1m', normalise(self._comes(r)))} "
                return any(
                    f" {' '.join(said[i:])} " in comes and set() < set(said[:i]) - common <= about(r)
                    for i in range(1, len(said))
                )

            # the weekdays it must have. "every day" is said of weekdays too
            days = {"daily": "..+", "0123456": "..+", "weekly": ".", "repeating": ".+", "": ".*"}
            days = days.get(d["repeat"], d["repeat"])
            calls = [r for r in rows if r["call"]]
            rows = [
                r
                for r in rows
                if (r["call"] or (d["noun"] == "reminder" and not _TIMER_TEXT.fullmatch(r["text"])))
                and re.fullmatch(days, r["repeat"])
                and fits(r)
            ]
            if not rows and words == {"wake"} and calls:  # "wake me at 6 to run" keeps only "to run"
                return which.format(self._listed(calls))
            # "for tomorrow", "for 8" say when it comes, and the text of another can hold that word
            when = {"today", "tomorrow", "tonight", "am", "pm", "noon", "midnight", *_WEEKDAYS}
            if rows and (left := words - common) and all(w in when or w[0].isdigit() for w in left):
                return which.format(self._listed(rows))
            if not rows or (words and not words - common):
                return f"I couldn't find that {d['noun']}, so I haven't cancelled anything."
            if len({r["text"] for r in rows}) > 1:
                return which.format(self._listed(rows))
            # the same words at different times: all of them only if that was said, and with no time
            many = d["many"] and words - common <= about(rows[0])
            if len({self._item(r) for r in rows}) > 1 and not many:
                return (
                    f"{self._listed(rows)} I haven't cancelled any. Say it again with the time, or with "
                    f"{d['noun']}s instead of {d['noun']} to cancel them all."
                )
            self._cancel(rows)
            return _dot(f"Okay, cancelled: {', then '.join(map(self._item, rows))}")
        noun = a.target.removesuffix("s")
        if noun == "call":
            rows = [r for r in rows if r["call"]]
        else:  # "cancel all my reminders" takes the calls too: they are listed as such
            rows = [r for r in rows if bool(_TIMER_TEXT.fullmatch(r["text"])) == (noun == "timer")]
        if not rows:
            return "There was nothing to cancel."
        if a.target == noun and len(rows) > 1:
            return (
                f"{self._listed(rows)} I haven't cancelled any. Say cancel all my {noun}s to cancel them all."
            )
        self._cancel(rows)
        return f"Okay, cancelled {len(rows)}."

    def restores_calls(self, a: Action) -> bool:
        """Whether this brings back a call that repeats: as much as setting one."""
        return a.target == "back" and any(
            self.conn.execute(
                "SELECT 1 FROM reminders WHERE id=? AND call=1 AND repeat != ''", (i,)
            ).fetchone()
            for i in a.details["ids"]
        )

    def _cancel(self, rows: list[sqlite3.Row]) -> None:
        for r in rows:
            self.conn.execute("UPDATE reminders SET cancelled=? WHERE id=?", (now(), r["id"]))
        ids = {"ids": [r["id"] for r in rows]}
        journal(
            self.conn, Action("organise.reminders", target="back", details=ids, summary="bring them back")
        )

    # Notes and to-dos: Markdown in the work folder, where the owner can open and edit them too.

    def _file(self, name: str) -> Path:
        if name == "profile.md":
            return self.s.ahmad_work / "agents" / name
        return (self.laree.folder if name == "about.md" else self.s.ahmad_work / "notes") / name

    def _write(self, path: Path, lines: list[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")
        os.replace(tmp, path)  # the new file takes the folder's permissions, so the owner can still edit it

    def _lines(self, path: Path) -> list[str]:
        try:
            return path.read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError):  # locked by another program, or saved as something other than UTF-8
            raise Failed(
                f"I couldn't open {'your to-do list' if path.name == 'todo.md' else 'your notes'}."
            ) from None

    async def add_note(self, a: Action) -> str:
        entries = [x for x in a.details["text"].splitlines() if x.strip()]
        text = " ".join(entries)  # a note is one line of the file; each thing to do is one of its own
        if a.target == "todo":
            path, line = self._file("todo.md"), "\n".join(f"- [ ] {x}" for x in entries)
            said = "Okay, it's on your to-do list."
            if len(entries) > 1:
                said = f"Okay, {len(entries)} things added to your to-do list."
        elif a.target == "laree":
            path, line = self._file("about.md"), f"- {datetime.now():%Y-%m-%d}: {text}"
            said = _dot(f"Okay, I'll keep that for Laree: {text.rstrip('.')}")
        elif a.target == "agents":
            path, line = self._file("profile.md"), f"- {text}"
            said = _dot(f"Okay, my agents will know: {text.rstrip('.')}")
            try:
                agents.Desk(self.s).prepare()  # the questions in the file come first
            except OSError:
                raise Failed("I couldn't open my agents' folder just now.") from None
            if sum(len(x) + 1 for x in self._lines(path)) + len(line) >= agents.MAX_PROFILE:
                raise Failed(
                    "What my agents know about you is full. Shorten profile.md in their folder first."
                )
        else:
            stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
            path, line, said = self._file("notes.md"), f"- {stamp}: {text}", "Okay, noted."
        lines = self._lines(path)
        try:
            self._write(path, [*lines, line])
        except OSError:
            raise Failed("I couldn't write to your notes folder, so I haven't saved that.") from None
        undo = {"file": path.name, "old": line, "new": None, "line": len(lines)}
        journal(
            self.conn, Action("organise.notes", target="replace", details=undo, summary="take that back out")
        )
        return said

    async def calc(self, a: Action) -> str:
        return a.details["answer"]

    async def random(self, a: Action) -> str:
        d = a.details
        if a.target == "dice":
            return small.dice(d["count"])
        if a.target == "coin":
            return small.coin()
        return small.number(d["low"], d["high"])

    async def help(self, a: Action) -> str:
        return CAN_DO

    async def news(self, a: Action) -> str:
        """The top headlines of a free RSS feed, read out as plain text. The feed is not trusted, so its size,
        its time and its characters are all limited."""
        url = self.s.ahmad_news_url
        if not url.startswith("https://"):
            raise Failed("I only read the news from a secure address.")
        try:
            async with (
                asyncio.timeout(NEWS_WAIT),
                httpx.AsyncClient() as c,
                c.stream("GET", url, timeout=6) as r,
            ):
                r.raise_for_status()
                body = b""
                async for part in r.aiter_bytes():  # stop reading at the cap, not after the whole download
                    body += part
                    if len(body) >= NEWS_BYTES:
                        break
            text = body[:NEWS_BYTES].decode(r.encoding or "utf-8", "replace")
        except (httpx.HTTPError, TimeoutError, LookupError):  # LookupError: a charset python does not know
            raise Failed("I couldn't get the news just now.") from None
        titles = [
            " ".join(_CONTROL.sub(" ", html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", t))).split())
            for t in _TITLE.findall(text)
        ]
        titles = [_dot(t.rstrip(".")) for t in titles if t][:NEWS_COUNT]
        if not titles:
            raise Failed("I couldn't make out any headlines.")
        return "The top headlines: " + " ".join(titles)

    async def read_todo(self, a: Action) -> str:
        if a.target == "note":
            notes = [
                _NOTE_STAMP.sub("", x) for x in self._lines(self._file("notes.md")) if x.startswith("- ")
            ]
            if not notes:
                return "You haven't made any notes yet."
            return _dot("Your latest notes: " + ". ".join(x.rstrip(".") for x in notes[-3:][::-1]))
        open_ = [x[6:] for x in self._lines(self._file("todo.md")) if x.startswith("- [ ] ")]
        if not open_:
            return "Your to-do list is empty."
        head = f"You've got {len(open_)} things on your list: " if len(open_) > 1 else "Just one thing: "
        more = f", and {len(open_) - 5} more" if len(open_) > 5 else ""
        return _dot(head + ", ".join(open_[:5]) + more)

    async def change_notes(self, a: Action) -> str:
        d = a.details
        if a.target == "tick":
            path = self._file("todo.md")
            lines = self._lines(path)
            want = d["what"]  # normalised, so compare with the lines normalised too ("sams" vs "Sam's")
            i = next(
                (
                    i
                    for i, x in enumerate(lines)
                    if x.startswith("- [ ] ") and f" {want} " in f" {normalise(x[6:])} "
                ),
                None,
            )
            if i is None:
                return f"I couldn't find {d['what']} on your to-do list."
            old, lines[i] = lines[i], "- [x] " + lines[i][6:]
            undo = {"file": path.name, "old": lines[i], "new": old, "line": i}
            said = f"Okay, ticked off {lines[i][6:]}."
        else:  # "replace": undoing an add or a tick
            path = self._file(d["file"])
            lines = self._lines(path)
            i = d.get("line", -1)  # that exact line: an identical one elsewhere is a different entry
            old = d["old"].split("\n")  # several, if they were added together
            if i < 0 or lines[i : i + len(old)] != old:
                return "That's already changed in the file, so I've left it."
            lines[i : i + len(old)] = [] if d["new"] is None else [d["new"]]
            undo, said = None, "Okay, taken back."
        try:
            self._write(path, lines)
        except OSError:  # an undo stays in the journal, so "undo that" can be said again once it's fixed
            raise Failed("I couldn't write to your notes folder, so nothing's changed.") from None
        if undo:
            journal(
                self.conn, Action("organise.notes", target="replace", details=undo, summary="untick that")
            )
        return said
