from urllib.parse import urlsplit

from pydantic import ValidationError

from contracts.agent import AgentAnswer


class InvalidAnswerError(ValueError):
    pass


def validate_answer(raw: object) -> AgentAnswer:
    """Validate the result before opening a transaction to save the answer."""
    try:
        if isinstance(raw, AgentAnswer):
            # Revalidate even instances created with model_construct or later mutated.
            raw = raw.model_dump(warnings=False)
        answer = AgentAnswer.model_validate(raw)
        if not answer.content.strip():
            raise ValueError("Answer content must not be blank.")
        if answer.basis == "conversation" and answer.sources:
            raise ValueError("A conversation answer must not cite documents.")
        if answer.status == "answered" and answer.basis == "documents" and not answer.sources:
            raise ValueError("An answered question must include sources.")

        texts = [answer.content]
        for source in answer.sources:
            url = urlsplit(source.url)
            web_source = url.scheme in {"http", "https"} and bool(url.hostname)
            local_source = url.scheme == "file" and not url.netloc and url.path.startswith("/")
            if not (web_source or local_source):
                raise ValueError("Source URLs must be HTTP(S) URLs or absolute local file URIs.")
            texts.extend(source.model_dump().values())
        for value in texts:
            if "\x00" in value:
                raise ValueError("Answer fields must not contain null characters.")
            value.encode("utf-8")
    except (ValidationError, ValueError, TypeError) as error:
        raise InvalidAnswerError("The answer does not satisfy the agent contract.") from error
    return answer
