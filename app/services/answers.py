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
        if answer.status == "answered" and not answer.sources:
            raise ValueError("An answered Playbook question must include sources.")

        texts = [answer.content]
        for source in answer.sources:
            url = urlsplit(source.url)
            if url.scheme not in {"http", "https"} or not url.hostname:
                raise ValueError("Source URLs must be absolute HTTP or HTTPS URLs.")
            texts.extend(source.model_dump().values())
        for value in texts:
            if "\x00" in value:
                raise ValueError("Answer fields must not contain null characters.")
            value.encode("utf-8")
    except (ValidationError, ValueError, TypeError) as error:
        raise InvalidAnswerError("The answer does not satisfy the agent contract.") from error
    return answer
