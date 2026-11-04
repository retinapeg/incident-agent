"""
RAG playground: build a tiny retriever from scratch, one function at a time.

The "R" in RAG = Retrieval. Before an LLM answers, we find the few pieces of
text most relevant to the question and hand ONLY those to the model, with
their sources, so the answer is grounded and citable.

Work through the steps IN ORDER. After each step run:
    python3 -m unittest test_rag_playground -v
and only the tests for the steps you've done should pass. No AI while coding.
"""
import math
import re

# A tiny "knowledge base": runbook chunks from a bank's IT-ops team.
# Each chunk has an id (the citation) and its text.
DOCS = {
    "RB-101#cpu": "High CPU on a batch server is often a scheduled job. Check the job schedule before restarting anything.",
    "RB-101#restart": "Restarting the report-worker service is reversible but needs approval from an L2 engineer.",
    "RB-205#disk": "When disk usage passes 90 percent, rotate the logs and archive old reports.",
    "RB-310#db": "Never restart the payments database during business hours. Raise a change request instead.",
}

STOPWORDS = {"a", "an", "the", "is", "on", "of", "to", "and", "or", "but", "before", "from", "when", "during", "anything", "instead", "often", "needs"}


# STEP 1 ------------------------------------------------------------------
def tokenize(text):
    """Lowercase the text, split it into words (letters and digits only),
    and drop STOPWORDS. Return a list of tokens in original order.

    tokenize("The CPU is HIGH!") -> ["cpu", "high"]
    Hint: re.findall(r"[a-z0-9]+", text.lower())
    """
    text = text.lower()
    tokens = re.findall(r"[a-z0-9]+", text)
    return [token for token in tokens if token not in STOPWORDS]

# STEP 2 ------------------------------------------------------------------
def term_counts(tokens):
    """Return a dict mapping each token to how many times it appears.

    term_counts(["cpu", "high", "cpu"]) -> {"cpu": 2, "high": 1}
    """
    dict_token = {}
    for t in tokens:
        dict_token[t] = 1 + dict_token.get(t,0)

    return dict_token






# STEP 3 ------------------------------------------------------------------
def document_frequency(docs):
    """For each token, count how many DIFFERENT documents contain it.
    `docs` is a dict {doc_id: text}. Return {token: number_of_docs}.

    A word that appears 3 times in ONE doc counts once.
    """
    df = {}

    for text in docs.values():
        s = set(tokenize(text))
        for w in s:
            df[w] = 1+df.get(w,0)

    return df 


# STEP 4 ------------------------------------------------------------------
def idf(token, df, n_docs):
    """Inverse document frequency: rare words matter more than common ones.
    Use: log((n_docs + 1) / (df.get(token, 0) + 1)) + 1

    A token in every doc gets a low score; a token in one doc gets a high one.
    """
    return math.log(((n_docs)+1)/(df.get(token,0)+1)) + 1


# STEP 5 ------------------------------------------------------------------
def score(query, text, df, n_docs):
    """Score how relevant `text` is to `query`:
    sum over each DISTINCT query token of  count_in_text * idf(token).
    Tokens that don't appear in the text contribute 0.
    """
    n_d = term_counts(tokenize(text))

    supp_q = set(tokenize(query))

    total = 0

    for w in supp_q:
        total += n_d.get(w,0)*idf(w,df,n_docs)
    return total


# STEP 6 ------------------------------------------------------------------
def search(query, docs, k=2):
    """Return the top-k results as a list of (doc_id, score) tuples,
    highest score first. Skip docs with score 0. Ties: sort by doc_id A->Z.
    Must NOT modify `docs`.
    """
    df = document_frequency(docs)
    N = len(docs)
    results = []
    for id,text in docs.items():
        s = score(query,text,df,N)

        if s > 0:

            results.append((id,s))
    results.sort(key=lambda r: (-r[-1],r[0]))
    return results[:k]


# STEP 7 ------------------------------------------------------------------
def build_prompt(question, docs, k=2):
    """Build the text we'd send to the LLM: the retrieved chunks, each
    prefixed with its citation in square brackets, then the question, then
    the rule. Exact format (one item per line):

        [RB-101#cpu] High CPU on a batch server ...
        [RB-101#restart] Restarting the report-worker ...
        Question: <question>
        Answer using only the sources above and cite them like [RB-101#cpu]. If they don't contain the answer, say "I don't know".

    If search returns nothing, the source lines are simply absent.
    """

    lines = []

    for doc_id, s in hits:
        lines.append(f"[{doc_id}] {docs[doc_id]}")
    lines.append(f"Question: {question})")
    lines.append('Answer using only the sources above and cite them like [RB-101#cpu]. If they don/'t contain the answer, say "I don'/t know".')
    return "/n".join(lines)


if __name__ == "__main__":
    q = "Can I restart the report-worker service?"
    print(search(q, DOCS))
    print(build_prompt(q, DOCS))
