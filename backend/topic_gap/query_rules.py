"""Rule-based junk filter for searched phrases: removes the clear non-business searches (careers, education, definitions,
events, consumer shopping, retail stock tips, local lookups) before any LLM call. Word lists live here in code, never in
a prompt. A phrase naming the market's industry ("market", "industry", "sector") is never junk, and a junk word that is
itself one of the market's name words is ignored (an education market keeps its own vocabulary)."""
import re

JUNK = {
    "career": r"\b(jobs?|salary|salaries|wages?|how much do(?:es)? .* (?:make|earn|pay)|pay (?:scale|per)|careers?|hiring|internships?|apprenticeships?|resume|interview questions|entry level|unemployment rate|analyst|engineer|specialist|administrator|technician|officer|representative|scientist|director|manager|advisor|investigator|research associate|how to become|become an?|best places to work|freshers?|work from home|job description)\b",
    "education": r"\b(courses?|classes|degrees?|bootcamps?|colleges?|universit(?:y|ies)|institutes?|academy|high school|years of school|phd|masters?|certifications?|certificates?|certified|exams?|quiz(?:zes)?|quizlet|syllabus|tutorials?|learn|study|students?|beginners?|books?|pdf|ppt|notes|podcasts?|youtubers?|youtube|thesis|essay|assignment|mcq|answers?|knowledge check|major|trainer|lab|protocols?|wikipedia|coursera|udemy|geeksforgeeks|gfg)\b",
    "definition": r"^(what|whats|what's|define|meaning|who|is it|why|how (?:to|do i|can i|does|is|do|long|many)|can|should|when|does|do|will|is|are)\b|\b(meaning|definition|vocabulary|key words|examples?|types of|in hindi|in tamil|in urdu|full form|abbreviation|what is it|how does it work|which is better|same as|difference|why .* (?:important|needed|matters)|best practices|tips|recipes?|process)\b",
    "event": r"\b(awareness (?:week|month|day)|month 20\d\d|summit|conference|expo|webinar|awards?|competitions?|games?|posters?|memes?|images?|pics|icon|logo|wallpaper|emoji|drawing|gif|design|ctf|hackathon|episode|quotes? (?:short|funny))\b",
    "local": r"\b(near me|nearby)\b",
    "consumer": r"\b(best|top \d+|reviews?|menu|benefits?|side effects|good for|bad for|healthy|calories|caffeine|free|cheap|buy online|amazon|walmart|costco|coupons?|discount|login|sign in|download|templates?|format|samples?|video|explained|headlines|news today|gift|helpline|number|newsletter)\b",
    "retail_invest": r"\b(stocks? to buy|good buy|etfs?|penny stocks?|share price|stock price|to invest in now|forum)\b",
}
EXEMPT = r"\b(market|industry|sector)\b"
_COMPILED = {k: re.compile(v) for k, v in JUNK.items()}
_EXEMPT = re.compile(EXEMPT)


def junk_reason(phrase: str, name_words: set[str]) -> str:
    """The junk category of `phrase` ('' when it is not junk). `name_words` are the market's own name words (lower case)."""
    p = phrase.lower()
    if _EXEMPT.search(p):
        return ""
    for k, rx in _COMPILED.items():
        m = rx.search(p)
        if m and m.group(0) not in name_words:
            return k
    return ""
