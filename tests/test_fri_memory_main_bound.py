"""Gene's note rules only ever refuse more than main's did (117db20, gene #245). That validator, kept verbatim beside
this test as a reference, must keep every note this one keeps: for the reviewed repros, and for generated and fuzzed
messages, with and without emoji, symbols, invisible characters and apostrophes spelled other ways."""
import functools
import importlib.util
import itertools
import random
import re
from pathlib import Path

from gene.fri_memory import personal_note


def reference(sha):
    path = Path(__file__).with_name(f'reference_fri_memory_{sha}.py')
    spec = importlib.util.spec_from_file_location(f'gene._fri_memory_{sha}', path)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = 'gene'
    spec.loader.exec_module(module)
    return module.personal_note


PASSIVE = reference('117db20')
CLAIMS = [('games', 'i like chess'), ('nickname', 'call me dan'), ('nickname', 'my nickname is dan'),
          ('music', 'my fav band is slowdive'), ('projects', 'im building a mod'), ('nickname', 'call me comet')]


# The tests ask about the same messages more than once: each answer is worked out once.
@functools.lru_cache(maxsize=2**16)
def keeps(validator, category, evidence, text):
    return validator({'category': category, 'evidence': evidence}, text) is not None


def leaks(messages, bound=PASSIVE):
    """Each (category, evidence, text) this module keeps and the bound refuses."""
    return [(category, evidence, text) for category, evidence, text in messages
            if keeps(personal_note, category, evidence, text) and not keeps(bound, category, evidence, text)]


# Every leak the reviews found, and the shapes around them: none may be kept.
REVIEWED = [
    # Sol round 1: inverted, parenthetical, name-like and long-modifier reports; "you"; a condition on the line before.
    'said jo, i like chess', 'SAID JO, i like chess', 'said jo \U0001F602 i like chess', 'says kev, i like chess',
    'my mom, as usual, said that, i like chess', 'May said earlier, i like chess', 'Will said earlier, i like chess',
    'she really really really really really said earlier, i like chess', 'So just said jo, i like chess',
    'you really really really really really said earlier, i like chess', 'ya just said jo, i like chess',
    'fri really really really really really said earlier, i like chess', 'bro just said jo, i like chess',
    'i like chess, my friends write', 'i like chess, you say', 'whenever we play\nplease call me dan',
    # Sol round 2: first-person quotation, a passive past an adverb, "ya", conditions across courtesy lines.
    'i am quoting my mom here, i like chess', 'i like chess, i quoted my mom', 'let me quote my mom, i like chess',
    'a quote from my mom, i like chess', 'i was just told by my mom, i like chess',
    'i like chess, or so i was just told by jo', 'i like chess, i’m told by jo', 'i like chess, or so ya say',
    "if i win\nif that's ok\nplease call me dan", 'if i win, then\nplease call me dan',
    # The own clauses round 1 and 2 kept that main refuses.
    'i was saying earlier, i like chess', 'let me tell you, i like chess', 'believe me, i like chess',
    'just a thought but i like chess', 'i keep saying i like chess', 'i texted jo earlier, i like chess',
    'been thinking all day, i like chess', 'ask anyone, i like chess', 'i like chess, i told jo about it',
    'i like chess and i wrote a song', 'just told jo, i like chess', 'told my mom, i like chess',
    # gene #186 and #187: continued conditions, long modifier runs, second person.
    'if i win\nand finish the match early\nplease call me comet', 'if i win, and finish early\nplease call me comet',
    'i lost\nand finished early\nplease call me comet', 'i like chess, or so ya still always really just say',
    'i like chess yall say', 'i like chess you guys say', "i like chess if y'all ask me", 'i like chess, makes yall think',
    "i like chess, makes y'all think", 'my writing is messy, i like chess', "i've recently been writing songs, i like chess",
    'writing is fun, i like chess', 'the swearing was wild, i like chess', 'my mom writing that, i like chess',
    'her writing says i like chess', 'my writing i like chess', 'i was recently told by jo, i like chess',
    # Sol round 1 of #189: an attribution past a noun or activity use, and an aside inside an attribution clause.
    'her writing makes it perfectly clear that i like chess', 'after writing in her diary that i like chess, jo laughs',
    'writing is how jo communicates that i like chess',
    "i like chess, or so the line makes yall think, those are jo's words",
    # gene #190: an emoji or an apostrophe spelled another way inside a report or a condition.
    'if i win\nand finish \U0001F602 early\nplease call me comet', 'i like chess, my mom \U0001F602 would say',
    'i like chess, or so you \U0001F602 always really just still say', 'i like chess, y\u2018all say',
    'i like chess, my mom <:kek:123456789012345678> would say', 'i like chess, my mom \u2764\uFE0F would say',
    # gene #231: what only spaced refuses, and a line break inside the report itself.
    'have' + chr(0xA0) + 'to say ;- / i like chess', 'i like chess, my mom :- /\nwould\nsay',
    # gene #236: what only bridged refuses, a chained auxiliary, and a report verb outside the vocabulary.
    'must\nsay :-\n/ i like chess', 'i like chess, my mom would\nhave\nsaid', 'i like chess, my mom would announce',
    # Sol round 1 of #238: a letter in another case in a wider report verb, and what only rejoined refuses.
    'i like chess, my mom confe' + chr(0x17F) * 2 + 'ed', 'i would\nonce have\nsaid hi\nplease call me dan',
    # gene #239: passive reports.
    "i've been informed that i like chess", 'i was reminded that i like chess',
    # Sol round 1 of #245: back-references after a wider verb, an apostrophe, and a report heard.
    'i like chess, or so she explained it to me', 'i like chess, she joked that i do',
    'i' + chr(0xFF07) + 'm informed that i like chess', 'i heard that i like chess',
    # Sol round 2 of #245: what round 1's loosening of #238's reading kept.
    'i like chess, she joked that i really do', 'i like chess, she joked that i do indeed',
    'i like chess, she joked that i' + chr(0x200B) + ' do', 'i like chess, she explained that one',
    'i like chess, she explained that much', 'i like chess, or so she would have already explained my plan',
    'she warned my mom that i like chess', 'she mentioned my belief that i like chess', 'announced my mom, i like chess',
    'i like chess, she joked that you really do',
    # gene #254: rejoined's witness against the passive reading, a time before the claim, and longer objects the claim
    # follows.
    'i was\nonce would\ntold hi\nplease call me dan', 'i was reminded on monday that i like chess',
    'i was informed via a short letter that i like chess',
    # Sol round 1 of #259: what its object exemption kept, and main refuses.
    'i like chess, i heard last week', 'i like chess, i heard secondhand', 'i heard a rumor from my mom, i like chess',
    'i like chess, i heard la' + chr(0x17F) + 't week', 'i like chess, i heard last' + chr(0xA0) + 'week',
    'i like chess, i was informed a few weeks ago', 'i like chess, i was informed via a short letter',
]


def test_no_reviewed_repro_is_kept_where_a_bound_refuses_it():
    messages = [(category, evidence, text) for text in REVIEWED for category, evidence in CLAIMS if evidence in text]
    assert len(messages) == len(REVIEWED)
    assert not leaks(messages)


SUBJECTS = ['', 'i ', 'we ', 'my mom ', 'jo ', 'she ', 'they ', 'people ', 'you ', 'ya ', 'u ', 'fri ', 'bro ', 'May ',
            'Will ', 'So ', 'Just ', 'who ', 'it ', 'lol ', 'MY MOM ', 'everyone ', 'the boys ', 'yall ', "y'all ",
            'you guys ', 'my ', 'the ', 'a ', "i've ", 'her ']
MODIFIERS = ['', 'was ', 'just ', 'really ', 'lol ', 'keeps ', 'has been ', 'was just ', 'really '*5, "i'm ", 'am ',
             'still always really just ', 'lol lol lol lol ', 'recently been ', 'finally ', 'is ', 'was recently ']
VERBS = ['say', 'said', 'says', 'saying', 'told', 'tell', 'telling', 'quoted', 'quoting', 'quote', 'insist', 'insists',
         'swear', 'swearing', 'sworn', 'wrote', 'written', 'writing', 'texted', 'texting', 'text', 'asked', 'asking',
         'reckon', 'reckoning', 'claims', 'believe', 'thought', 'think', 'thinking', 'according to']
OBJECTS = ['', 'me ', 'jo ', 'to me ', 'that ', 'it ', 'it down ', 'earlier ', 'by my mom ', 'a song ', 'all day ']
SEPARATORS = [' ', ', ', ' lol ', ', honestly, ', ' and ', ' - ', ', so ', ' \U0001F602 ', '\n', ': ']
TAILS = ['', ', i think', ', ive written a song', ', or so i was told', ', you say', ', ya say', ' if you ask me',
         ', my parents say', ', who would think', ' whenever we play', ' if that makes sense', ', she has written',
         ', or so ya still always really just say', ' yall say', ' you guys say', ' if yall ask me', ' if you guys ask me',
         ', makes yall think', ", makes y'all think", ', my mom lol lol lol lol would say', ' u say', ' is fun',
         ' is messy']


def generated(count, seed):
    rng = random.Random(seed)
    for _ in range(count):
        category, evidence = rng.choice(CLAIMS)
        lead = (rng.choice(SUBJECTS) + rng.choice(MODIFIERS) + rng.choice(VERBS) + ' ' + rng.choice(OBJECTS)).strip()
        if rng.random() < 0.2:
            lead = rng.choice(VERBS) + ' ' + rng.choice(SUBJECTS).strip()  # Inverted: "said jo".
        before = '' if rng.random() < 0.15 else lead + rng.choice(SEPARATORS)
        yield category, evidence, before + evidence + rng.choice(TAILS)


# Sol round 1 of #189: a report word used as a noun or an activity, then an attribution any number of words on, and
# an aside to the listener inside someone else's clause after the claim.
NOUN_LEADS = ['her writing', 'my writing', 'after writing', 'writing', 'the swearing', 'tired of texting',
              "i've recently been writing", 'texting', 'my texting', 'i finally finished writing', 'the writing']
NOUN_MIDDLES = ['', 'makes it', 'makes it perfectly clear', 'is how jo communicates', 'in her diary', 'all night',
                'is fun', 'was wild', 'shows', 'proves to everyone', 'is messy,', 'songs,']
NOUN_JOINS = [' that ', ', ', ' ', ' saying ', ' and ', ' so ', ': ']
NOUN_TAILS = ['', ', jo laughs', ", or so the line makes yall think, those are jo's words", ' makes yall think',
              ', makes you guys think', ' if yall ask me', ", those are jo's words", ", or so the note makes ya think",
              ', or so her post makes y\'all think, says jo', ' if you guys ask me lol']


def attributions(count, seed):
    rng = random.Random(seed)
    for _ in range(count):
        category, evidence = rng.choice(CLAIMS)
        lead = f'{rng.choice(NOUN_LEADS)} {rng.choice(NOUN_MIDDLES)}'.strip() + rng.choice(NOUN_JOINS)
        yield category, evidence, ('' if rng.random() < 0.1 else lead) + evidence + rng.choice(NOUN_TAILS)


WORDS = ['i', 'my', 'mom', 'jo', 'she', 'they', 'you', 'ya', 'we', 'said', 'say', 'says', 'told', 'quoted', 'writing',
         'written', 'texting', 'swearing', 'insists', 'was', 'just', 'really', 'lol', 'so', 'and', 'but', 'if', 'when',
         'whenever', 'win', 'play', 'please', 'then', "that's", 'ok', 'it', 'down', 'that', 'by', 'me', 'May', 'Will',
         'according', 'to', 'who', 'would', 'think', 'not', 'jk', 'or', 'yall', "y'all", 'u', 'guys', 'still', 'always',
         'the', 'is', 'fun', 'messy', 'recently', 'been', 'finally', "i've", 'ask', 'makes', 'finish', 'early', 'her',
         'after', 'clear', 'how', 'communicates', 'diary', 'line', 'words', 'those', 'are', "jo's", 'of', 'tired']
MARKS = [' ', ' ', ' ', ', ', '\n', '. ', '? ', '! ', ' - ', ': ', ' (', ') ', ' "', '" ', ' \U0001F602 ']


def fuzzed(count, seed):
    rng = random.Random(seed)
    for _ in range(count):
        category, evidence = rng.choice(CLAIMS)
        tokens = [rng.choice(WORDS) for _ in range(rng.randint(0, 9))]
        at = rng.randint(0, len(tokens))
        tokens.insert(at, evidence)
        text = ''.join(token + rng.choice(MARKS) for token in tokens).strip()
        if rng.random() < 0.1:
            text = text.upper().replace(evidence.upper(), evidence)
        yield category, evidence, text


LINES = ['if i win', 'whenever we play', 'and finish the match early', 'or tie', 'and then', 'then', "if that's ok",
         'i lost', "if i win, i'll stream", 'and', 'or so', 'lol', 'and if i lose', 'until further notice', 'and you',
         'or stream, then', 'please']


def condition_lines(count, seed):
    """gene #186's shape: lines before a nickname that open, continue, cross or answer a condition."""
    rng = random.Random(seed)
    for _ in range(count):
        evidence = rng.choice(['call me dan', 'call me comet', 'my nickname is dan'])
        lines = [rng.choice(LINES) for _ in range(rng.randint(1, 4))]
        ending = rng.choice(['\n', '\n', ',\n', '\n\n', ' lol\n'])
        yield 'nickname', evidence, '\n'.join(lines) + ending + rng.choice(['', 'please ', 'pls ', 'and ']) + evidence


def test_generated_condition_lines_are_never_kept_where_a_bound_refuses_them():
    messages = list(condition_lines(20000, 186))
    assert sum(keeps(PASSIVE, c, e, t) for c, e, t in messages) > 2000  # Many kept.
    assert not leaks(messages)


def test_generated_reports_and_conditions_are_never_kept_where_a_bound_refuses_them():
    messages = list(generated(20000, 172))
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000  # Many refused.
    assert not leaks(messages)


def test_generated_attributions_past_a_noun_or_activity_are_never_kept_where_a_bound_refuses_them():
    messages = list(attributions(20000, 189))
    # Many kept, by #189 too (836), which refuses most of these attributions already.
    assert sum(keeps(PASSIVE, c, e, t) for c, e, t in messages) > 500
    assert not leaks(messages)


def test_fuzzed_messages_are_never_kept_where_a_bound_refuses_them():
    messages = list(fuzzed(20000, 173))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1000
    assert not leaks(messages)


SPRINKLES = ['\U0001F602', '\u2764\uFE0F', '\U0001F468\u200D\U0001F469\u200D\U0001F467', '<:kek:123456789012345678>',
             '<a:dance:98765432109876543>', '\U0001F44D\U0001F3FD', '1\uFE0F\u20E3', '\U0001F1FA\U0001F1F8', '\u2B50',
             # gene #198: older symbols, text faces.
             '\U000000A9\U0000FE0F', '\U00002049', '\U00002122', '\U00002194', ':)', ';P', 'xD', '<3']
CURLY = ['\u2018', '\u201B', '\u2032', '\uFF07', '\u00B4', '\u2019', '\U000002BC', '\U000002BB']
# gene #198: what may sit inside a word, invisible or not.
INSIDE = ['\U0000200B', '\U00002060', '\U000000AD', '\U0000200D', '\U0001F602']


def sprinkled(messages, seed):
    """gene #190's and #198's shapes: each message with emoji standing in for spaces or added beside them, invisible
    characters and emoji inside its words, and its apostrophes spelled other ways, so every reading is tried against
    every bound."""
    rng = random.Random(seed)
    for category, evidence, text in messages:
        at = text.find(evidence)
        head, tail = text[:at], text[at + len(evidence):]

        def scatter(part):
            part = re.sub(r"(?<=\w)'(?=\w)", lambda _: rng.choice(CURLY), part)
            part = re.sub(r"(?<=\w)(?=\w)", lambda _: rng.choice(INSIDE) if rng.random() < 0.03 else '', part)
            return re.sub(r' ', lambda _: rng.choice([' ', ' ', f' {rng.choice(SPRINKLES)} ', rng.choice(SPRINKLES)]),
                          part)
        yield category, evidence, scatter(head) + evidence + scatter(tail)


def test_messages_with_emoji_and_other_apostrophes_are_never_kept_where_a_bound_refuses_them():
    messages = list(sprinkled(itertools.chain(generated(8000, 190), condition_lines(8000, 1900),
                                              attributions(4000, 19000), fuzzed(8000, 190000)), 190))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 2000
    assert sum(keeps(PASSIVE, c, e, t) for c, e, t in messages) > 2000
    assert not leaks(messages)


# gene #207's shapes: obfuscations stacked in one place. What shows nothing inside a face or a keycap, keycaps inside a
# word and around its apostrophe, slash faces attached to a word, and (#201 item 4) faces before an aside of the
# member's.
STACKS = ['\U0000200B', '\U00002060', '\U0000FE0F', '\U0000200B\U0000FE0F', '']
ATTACHED_FACES = [':P]', ':P)', ':/', ':-/', ';/', '=/', ':D', ';P']
KEPT_FACES = [';P', ':P', ';)', ':D', ';-)']
ASIDES_AFTER = ['i guess', 'i swear', 'we all know', 'i mean', 'lol i guess', 'i think', 'i thought', 'yeah i guess']


def stacked(messages, seed):
    rng = random.Random(seed)

    def keycap():
        return (rng.choice('0123456789#*') + rng.choice(['', '\U0000FE0F']) + rng.choice(STACKS) + '\U000020E3')

    def attached():
        face = rng.choice(ATTACHED_FACES)
        return face[0] + rng.choice(STACKS) + face[1:] + ' '

    def stack(part):
        part = re.sub(r"(?<=\w)'(?=\w)", lambda _: rng.choice(
            ["'", f'{keycap()}\U000002BC{keycap()}', f'{keycap()}\U00002019', '\U000002BC']), part)
        part = re.sub(r"(?<=\w)(?=\w)", lambda _: keycap() if rng.random() < 0.04 else '', part)
        return re.sub(r'(?<=\w) ', lambda _: rng.choice(
            [' ', ' ', ' ', attached(), f' {rng.choice(KEPT_FACES)} {rng.choice(ASIDES_AFTER)} ']), part)

    for category, evidence, text in messages:
        at = text.find(evidence)
        yield category, evidence, stack(text[:at]) + evidence + stack(text[at + len(evidence):])


def test_messages_with_stacked_obfuscations_are_never_kept_where_a_bound_refuses_them():
    messages = list(stacked(itertools.chain(generated(6000, 207), condition_lines(6000, 2070),
                                            fuzzed(6000, 20700)), 207))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1500
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000
    assert not leaks(messages)


# gene #212's shapes: slash faces with a nose, a trailing bracket or a backslash, attached or alone, with a space inside;
# shorthand and annotation controls inside faces, keycaps and words; and faces before a hedge of the member's from a
# wider vocabulary, past a run of modifiers, with what its clause says after it: nothing, the rest of an interrupted
# clause, a condition, a report, taking it back, or what looks like a clause of its own (Sol round 1 of #217).
SLASH_FACES = [':^/', ':/)', ':\\', ':-\\', ';\\)', ":'/]", '=/(', ':/ )', ':~/', ':~\\', ';-/ ]']
HIDDEN = ['\U0001BCA0', '\U0001BCA1', '\U0001BCA2', '\U0001BCA3', chr(0xFFF9), chr(0xFFFA), chr(0xFFFB), '\U0000200B',
          '']
HEDGES = ['i believe', 'i really honestly guess', 'i reckon', "i'd say", 'i know', 'we all know', 'i guess', 'i think',
          'i do honestly think', 'lol i suppose', 'i absolutely believe', 'i strongly think', 'i certainly hope',
          'i hope']
HEDGE_RESTS = ['', 'would say', 'when i win', 'if i win', 'my mom says', 'my mom says so', "i'm kidding", 'jk',
               'my opponent is kidding', 'its fun', 'when the game starts', 'my friends are better',
               'my mom is saying those exact words', 'that is only if i win', "it's not really true",
               'you win when we play', 'my opponent is good']


def asided(messages, seed, faces=None, hedges=None, breaks=None, rests=None):
    """The messages with #212's shapes stacked around the evidence: SLASH_FACES and HEDGES, or `faces` and `hedges`;
    with `breaks`, what stands after a face, before its hedge or the rest of the clause, instead of a space; and with
    `rests`, a face followed by one of them directly too (gene #231). Without them, the same messages as before."""
    rng = random.Random(seed)
    faces, hedges = faces or SLASH_FACES, hedges or HEDGES

    def after():
        return rng.choice(breaks) if breaks else ' '

    def hidden():
        return rng.choice(HIDDEN)

    def stack(part):
        part = re.sub(r"(?<=\w)(?=\w)", lambda _: hidden() if rng.random() < 0.03 else '', part)
        part = re.sub(r"(?<=\w)(?=\w)", lambda _: (rng.choice('0123456789') + '\U0000FE0F' + hidden() + '\U000020E3')
                      if rng.random() < 0.02 else '', part)
        return re.sub(r'(?<=\w) ', lambda _: rng.choice(
            [' ', ' ', ' ', (lambda face: face[0] + hidden() + face[1:])(rng.choice(faces)) + after(),
             ' ' + rng.choice(faces) + after(),
             f' {rng.choice(KEPT_FACES)}{after()}{rng.choice(hedges)} {rng.choice(HEDGE_RESTS)} '.replace('  ', ' '),
             # Two runs in a row, where #211's reading and the wider one drop different faces (both are read).
             f' {rng.choice(KEPT_FACES)}{after()}{rng.choice(hedges)} {rng.choice(KEPT_FACES)} {rng.choice(hedges)} ',
             *([' ' + rng.choice(faces) + after() + rng.choice(rests) + ' '] if rests else [])]),
            part)

    for category, evidence, text in messages:
        at = text.find(evidence)
        yield category, evidence, stack(text[:at]) + evidence + stack(text[at + len(evidence):])


def test_messages_with_212s_shapes_are_never_kept_where_a_bound_refuses_them():
    messages = list(asided(itertools.chain(generated(6000, 212), condition_lines(6000, 2120),
                                           fuzzed(6000, 21200)), 212))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1500
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000
    assert not leaks(messages)


# gene #221's shapes: slash faces with horizontal whitespace around the nose or the slash (F2), and hedges past
# modifiers outside #217's list, any word ending in -ly among them (F1), with #217's beside them.
SPACED_FACES = [':- /', ': -/', ': - /', ': /', ':-\t/', ':- \\', ':- / )', '; - \\ ]', ':~ /', '=  /']
MODIFIED_HEDGES = ['i probably think', 'i definitely believe', 'i firmly believe', 'i seriously think', 'i prob think',
                   'i def believe', 'i really probably honestly think', 'we lowkey seriously know', "i'd probably say",
                   'i genuinely guess', 'i believe', 'i guess']


def test_messages_with_221s_shapes_are_never_kept_where_a_bound_refuses_them():
    messages = list(asided(itertools.chain(generated(6000, 221), condition_lines(6000, 2210), fuzzed(6000, 22100)),
                           221, SPACED_FACES, MODIFIED_HEDGES))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1500
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000
    assert not leaks(messages)


# gene #226's shapes: slash faces with a Unicode space separator inside (item 2), and a line break after a face,
# before its hedge or the rest of a report, or inside a slash face (item 3).
SEPARATED_FACES = [':-' + chr(0xA0) + '/', ':' + chr(0x2009) + '/', ':' + chr(0x202F) + '-' + chr(0x202F) + '/',
                   ':-/' + chr(0xA0) + ')', ':' + chr(0x3000) + '/', ':-\n/', ': -\n/ ]', ':- /', ':/']
BREAKS = ['\n', '\r\n', ' \n ', '\n\n', chr(0xA0), chr(0x2028), ' ']


def test_messages_with_226s_shapes_are_never_kept_where_a_bound_refuses_them():
    messages = list(asided(itertools.chain(generated(6000, 226), condition_lines(6000, 2260), fuzzed(6000, 22600)),
                           226, SEPARATED_FACES, MODIFIED_HEDGES, BREAKS))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1500
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000
    assert not leaks(messages)


# gene #231's shapes: a line break inside the report itself, between an auxiliary or a modifier and its verb, after a
# face (and its own break) or with none.
BROKEN_REPORTS = ['would\nsay', 'would\r\nsay', 'would\n\nsay', 'would really\nsay', 'would\nsay so', 'did\ntell me',
                  'would\n' + chr(0x2028) + 'say', 'could\nsay', 'would\nhonestly\nsay', 'would say', 'says']


# gene #236's shapes: a chained auxiliary or an unlisted modifier split across lines, and report verbs outside the
# vocabulary, on one line or split.
CHAINED_REPORTS = ['would\nhave\nsaid', 'would\noften\nsay', 'has been\nsaying', 'will\nhave\ntold me',
                   'might\nhave\nmentioned', 'would announce', 'announced', 'explained it', 'would\nexplain', 'declared',
                   'whispered', 'pointed out', 'is always\nexplaining', 'would say', 'would\nsometimes\nsay']


def test_messages_with_236s_shapes_are_never_kept_where_a_bound_refuses_them():
    messages = list(asided(itertools.chain(generated(6000, 236), condition_lines(6000, 2360), fuzzed(6000, 23600)),
                           236, SEPARATED_FACES, MODIFIED_HEDGES, BREAKS, CHAINED_REPORTS))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1500
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000
    assert not leaks(messages)


def test_messages_with_231s_shapes_are_never_kept_where_a_bound_refuses_them():
    messages = list(asided(itertools.chain(generated(6000, 231), condition_lines(6000, 2310), fuzzed(6000, 23100)),
                           231, SEPARATED_FACES, MODIFIED_HEDGES, BREAKS, BROKEN_REPORTS))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1500
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000
    assert not leaks(messages)



# gene #239's and #242's shapes: passive reports before or after the claim, with any auxiliary, contraction,
# apostrophe or modifier; and wider report verbs with an object, a clause, a pointer or the person told after them,
# after the claim, or before it.
PASSIVE_SUBJECTS = ['i ', 'we ', 'she ', 'they ', 'jo ', '', "i'", 'i' + chr(0x2019)]
PASSIVE_RUNS = ['was ', 'were ', "'ve been ", 've been ', 'have been ', 'has been ', 'got ', 'get ', 'am ', "'m ",
                'been ', 'was just ', 'was kindly ', 'were already ', chr(0x2019) + 've been ', 'was\n', 'was really ']
PASSIVE_VERBS = ['informed', 'reminded', 'notified', 'assured', 'advised', 'warned', 'told', 'kindly informed']
PASSIVE_AFTER = [' that ', ' ', ' by my mom that ', ', ', ' lol ', ' of this: ', ' about it: ', '\n',
                 ' yesterday to rest, ', ' yesterday of it: ', ' again that ']
# gene #254: longer objects with the claim after them in their clause, a time before the claim, a pointer back at it,
# an aside, a source, and perceptions with the claim in their clause (see OWN_OBJECTS for those that end it).
LONGER = [' via a short letter that ', ' a refund for the ticket that ', ' on monday that ', ' on monday, ',
          ' via email\nthat ', ' about it, ', ' the album ', ' birds say ', ' of the rules and ', ' lol, ',
          ' from my mom, ', ' the, ']
PASSIVE_AFTER += LONGER
REPORT_AFTER = ['my score', 'that rule', 'it to everyone', 'it to me', 'i practice more', 'we play more',
                'loudly about lag', 'about lag', 'that', 'it', 'me', 'to me that', '', 'so', 'my nickname is dan',
                'it lol', 'this', 'that i', 'my', 'it to', 'loudly', 'she is moving', 'my fav band is',
                # Sol round 1 of #245: back-references, and a determiner.
                'that i do', 'i am too', "that i don't lol", 'this to me', 'so to everyone', 'this rule']
# Sol round 1 of #245, B4: a report heard, before the claim or after it.
HEARD_RUNS = ['i heard', "i've heard", 'i hear', 'we heard', 'she heard', 'i have heard', 'i' + chr(0xFF07) + 've heard',
              'i really heard']
WIDER = ['announced', 'explained', 'suggested', 'complained', 'mentioned', 'pointed out', 'would announce',
         'has been explaining', 'whispered', 'let slip']


def passive_and_object_reports(count, seed):
    rng = random.Random(seed)
    for _ in range(count):
        category, evidence = rng.choice(CLAIMS)
        passive = rng.choice(PASSIVE_SUBJECTS) + rng.choice(PASSIVE_RUNS) + rng.choice(PASSIVE_VERBS)
        report = (rng.choice(SUBJECTS) + rng.choice(WIDER) + ' ' + rng.choice(REPORT_AFTER)).strip()
        if rng.randrange(5) == 0:  # Heard in place of the passive run, or after "or so" in place of the report.
            passive = rng.choice(HEARD_RUNS)
            report = 'or so ' + report
        shape = rng.randrange(4)
        if shape == 0:
            text = passive + rng.choice(PASSIVE_AFTER) + evidence
        elif shape == 1:
            text = evidence + rng.choice([', ', ', or so ', ' ', '\n', ' :- / ']) + passive + rng.choice(
                ['', '', '', ' it', '\nlol', ' on monday', ' lol', ' from jo', ' the'])
        elif shape == 2:
            text = evidence + rng.choice([', ', ' ', ', and ', '\n', '; ']) + report
        else:
            text = rng.choice(['lol ok, ', '', 'ok so, ', 'honestly ']) + report + rng.choice([' ', ' that ', ': ']) + evidence
        yield category, evidence, text


def test_messages_with_239s_and_242s_shapes_are_never_kept_where_a_bound_refuses_them():
    messages = list(asided(passive_and_object_reports(18000, 239), 239, SEPARATED_FACES, MODIFIED_HEDGES, BREAKS,
                           CHAINED_REPORTS))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 1500
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 5000
    assert not leaks(messages)


# gene #254 items 1 and 2's shapes: a report heard with something after it ("i hear birds, …"), and a passive verb with
# a longer object ("informed via a short letter, …"), each ending its clause, with Sol round 1 of #259's: a time, a
# manner, hearsay or an attribution after the verb. Main refuses most; this keeps none it refuses (refuse-only: an
# object exemption can't tell an unrelated object from a time, a source, an attribution or the claim itself).
PERCEIVED = [' birds, ', ' music\n', ' the new album yesterday, ', ' birds\n', ' some music, ', ' the album. ',
             ' last week, ', ' secondhand\n', ' a rumor from my mom, ', ' last' + chr(0xA0) + 'week. ']
OWN_OBJECTS = [' via a short letter, ', ' a refund for the ticket, ', ' via a short letter\n', ' a few weeks ago, ']


def perceptions(count, seed):
    rng = random.Random(seed)
    for _ in range(count):
        category, evidence = rng.choice(CLAIMS)
        shape = rng.randrange(3)
        if shape == 0:
            yield category, evidence, rng.choice(HEARD_RUNS) + rng.choice(PERCEIVED + LONGER) + evidence
        elif shape == 1:
            passive = rng.choice(PASSIVE_SUBJECTS) + rng.choice(PASSIVE_RUNS) + rng.choice(PASSIVE_VERBS)
            yield category, evidence, passive + rng.choice(OWN_OBJECTS + LONGER) + evidence
        else:
            yield category, evidence, evidence + rng.choice([', ', '. ', '\n']) + rng.choice(HEARD_RUNS) + rng.choice(
                [' music', ' birds', ' the new album', ' some birds yesterday', ' the album', ' it', ' that', ' so',
                 ' on monday', ' from my mom', ' about it', ' lol', ' the', ' last week', ' secondhand'])


def test_messages_with_254s_objects_are_never_kept_where_a_bound_refuses_them():
    messages = list(asided(perceptions(6000, 254), 254, SEPARATED_FACES, MODIFIED_HEDGES, BREAKS, CHAINED_REPORTS))
    assert sum(keeps(personal_note, c, e, t) for c, e, t in messages) > 200
    assert not leaks(messages)

# Sol round 2 of #259 (R2-B1): evidence holding a passive verb or a report heard of its own, with what may follow it in
# the message. CLAIMS hold none, and main's passive reading reads one in the evidence alone, so the two differ and main
# refuses: a reading that read the message the same way would keep it.
VERB_CLAIMS = [('conversation', 'i like people that are informed'), ('hobbies', 'i like a bot that hears'),
               ('conversation', 'i like being reminded'), ('hobbies', 'i like music people have heard'),
               ('conversation', 'i like being told the truth'), ('games', 'i like games where you get warned'),
               ('conversation', 'i like friends who are assured'), ('hobbies', 'i like songs that i hear'),
               ('conversation', 'i like being notified'), ('games', 'i like being advised')]
VERB_TAILS = ['', ' about it', ' about ' + chr(0x131) + 't', '\nthe album', ' the album', ' of the rules', ' via email',
              ' you', ' a refund', ' lol', ', ok', ' about this tournament', ' of the rules and schedule', '\r\nok',
              ' on monday', ' that i like chess', ' about it\nok', ' of', ' about', ' the', ' it', ' birds', ' to rest',
              ' about the plan: ok', ' of the rules\r\n', ' about this', ' via a short letter', ' a refund for the ticket']


def evidence_with_verbs(count, seed):
    rng = random.Random(seed)
    for _ in range(count):
        category, evidence = rng.choice(VERB_CLAIMS)
        yield category, evidence, (rng.choice(['', 'ok ', 'lol\n', 'gg. ', 'i like chess, ']) + evidence +
                                   rng.choice(VERB_TAILS) + rng.choice(['', '.', '\nlol', ' haha', ', i like chess']))


def test_evidence_with_a_verb_of_its_own_is_never_kept_where_a_bound_refuses_it():
    messages = list(asided(evidence_with_verbs(4000, 259), 259, SEPARATED_FACES, MODIFIED_HEDGES, BREAKS,
                           CHAINED_REPORTS))
    assert sum(not keeps(PASSIVE, c, e, t) for c, e, t in messages) > 500
    assert not leaks(messages)


def test_the_bound_is_a_real_check():
    """The bound is not this module under another name: it refuses a report, and keeps one this module refuses."""
    note = {'category': 'games', 'evidence': 'i like chess'}
    assert PASSIVE(note, 'i like chess, my mom would say') is None
    assert PASSIVE(note, 'i was told\nthat i like chess') is not None
    assert personal_note(note, 'i was told\nthat i like chess') is None


def test_every_name_mains_validator_has_keeps_its_value():
    """gene #226: a new reading's names never shadow one main's rules read (a regex string named CONTINUES once
    replaced the condition lines' continuation words, and kept what main refused). Every constant and pattern of main's
    module (117db20, gene #245) is the same here; only functions differ."""
    import gene.fri_memory as current
    for name, value in PASSIVE.__globals__.items():
        if name.startswith('__') or callable(value) and not hasattr(value, 'pattern'):
            continue
        mine = getattr(current, name)
        assert (mine.pattern == value.pattern) if hasattr(value, 'pattern') else mine == value, name


def test_a_messages_readings_are_read_in_the_same_order_whatever_the_hash_seed():
    """Which reading refuses first decides how much is read (#211's linearity fix): their order is fixed in the code,
    never a set's, so it's the same in every process, whatever its hash seed."""
    import os
    import subprocess
    import sys
    script = ('import json, sys; from gene.fri_memory import readings_of; '
              'print(json.dumps(readings_of(sys.argv[1], sys.argv[2])))')
    text = 'if i win ;P i believe\nmy mom:\U0001BCA0P] would s\U0001F602ay i like chess :^/ ok'
    runs = {subprocess.run([sys.executable, '-c', script, text, 'i like chess'], capture_output=True, text=True,
                           check=True, env={**os.environ, 'PYTHONHASHSEED': seed}).stdout for seed in ('0', '1', '2', '3')}
    assert len(runs) == 1 and len(json_list := __import__('json').loads(runs.pop())) > 4
    assert len({tuple(reading) for reading in json_list}) == len(json_list)  # Each once.
