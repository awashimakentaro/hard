import { type NextRequest, NextResponse } from "next/server"

type PhotoPayload = string | { data: string; filename?: string; mime?: string }
type NormalizedPhotoPayload = string | { data: string; filename?: string; mime?: string }

const DATA_URL_PATTERN = /^data:(?<mime>[-\w+.\/]+);base64,(?<data>[A-Za-z0-9+/=\s]+)$/

function normalizePhotoPayload(payload: PhotoPayload): NormalizedPhotoPayload {
  if (typeof payload === "string") {
    return normalizeDataUrl(payload)
  }

  if (payload && typeof payload.data === "string") {
    const normalized: { data: string; filename?: string; mime?: string } = {
      data: normalizeDataUrl(payload.data),
    }

    if (payload.filename && typeof payload.filename === "string") {
      normalized.filename = payload.filename
    }

    if (payload.mime && typeof payload.mime === "string") {
      normalized.mime = payload.mime
    }

    return normalized
  }

  throw new Error("invalid photo payload")
}

function normalizeDataUrl(value: string): string {
  const trimmed = value.trim()
  const match = trimmed.match(DATA_URL_PATTERN)

  if (!match || !match.groups) {
    throw new Error("unsupported photo format")
  }

  const { mime, data } = match.groups
  const compactData = data.replace(/\s+/g, "")
  return `data:${mime};base64,${compactData}`
}

export async function POST(request: NextRequest) {
  try {
    const body = await request.json()
    const { name, photos, timestamp } = body ?? {}

    if (!Array.isArray(photos) || photos.length === 0) {
      return NextResponse.json(
        {
          success: false,
          message: "写真が見つかりませんでした",
          error: "missing_photos",
        },
        { status: 400 },
      )
    }

    const normalizedPhotos = photos.map(normalizePhotoPayload)

    const phpBackendUrl =
      process.env.PHP_BACKEND_URL || "http://localhost:8000/api/receive-photos.php"

    const response = await fetch(phpBackendUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        name: typeof name === "string" ? name : undefined,
        label: typeof name === "string" ? name : undefined,
        photos: normalizedPhotos,
        timestamp:
          typeof timestamp === "number" || typeof timestamp === "string"
            ? timestamp
            : undefined,
      }),
    })

    if (!response.ok) {
      throw new Error(`PHP backend request failed: ${response.status}`)
    }

    const result = await response.json()

    return NextResponse.json({
      success: true,
      message: "データをPHPバックエンドに送信しました",
      result,
    })
  } catch (error) {
    console.error("Error sending to PHP backend:", error)
    return NextResponse.json(
      {
        success: false,
        message: "PHPバックエンドへの送信に失敗しました",
        error: error instanceof Error ? error.message : "Unknown error",
      },
      { status: 500 },
    )
  }
}
