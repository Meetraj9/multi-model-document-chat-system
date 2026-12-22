import "server-only"

import schema from "@/openapi.json"

/** Limits the API declares in its schema, so the forms match what it accepts. */
export const questionMaxLength: number =
  schema.components.schemas.QuestionRequest.properties.question.maxLength
