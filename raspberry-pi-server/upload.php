<?php
header('Access-Control-Allow-Origin: *');
header('Access-Control-Allow-Methods: POST, OPTIONS');
header('Access-Control-Allow-Headers: Content-Type');
header('Content-Type: application/json');

// OPTIONSリクエストの処理
if ($_SERVER['REQUEST_METHOD'] === 'OPTIONS') {
    http_response_code(200);
    exit();
}

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    http_response_code(405);
    echo json_encode(['error' => 'Method not allowed']);
    exit();
}

// 名前の取得
$name = isset($_POST['name']) ? trim($_POST['name']) : '';

if (empty($name)) {
    http_response_code(400);
    echo json_encode(['error' => 'Name is required']);
    exit();
}

// ディレクトリの作成
$baseDir = '/home/juggler/ken/image/dataset';
$targetDir = $baseDir . '/' . $name;

if (!file_exists($targetDir)) {
    if (!mkdir($targetDir, 0755, true)) {
        http_response_code(500);
        echo json_encode(['error' => 'Failed to create directory']);
        exit();
    }
}

// 写真の保存
$uploadedFiles = [];
$errors = [];

if (isset($_FILES['photos']) && is_array($_FILES['photos']['name'])) {
    $fileCount = count($_FILES['photos']['name']);
    
    for ($i = 0; $i < $fileCount; $i++) {
        if ($_FILES['photos']['error'][$i] === UPLOAD_ERR_OK) {
            $tmpName = $_FILES['photos']['tmp_name'][$i];
            $fileName = 'photo_' . ($i + 1) . '_' . time() . '.jpg';
            $targetPath = $targetDir . '/' . $fileName;
            
            if (move_uploaded_file($tmpName, $targetPath)) {
                $uploadedFiles[] = $fileName;
            } else {
                $errors[] = "Failed to save photo " . ($i + 1);
            }
        } else {
            $errors[] = "Error uploading photo " . ($i + 1);
        }
    }
}

// レスポンスの返却
if (count($uploadedFiles) > 0) {
    echo json_encode([
        'success' => true,
        'name' => $name,
        'directory' => $targetDir,
        'uploaded_count' => count($uploadedFiles),
        'files' => $uploadedFiles,
        'errors' => $errors
    ]);
} else {
    http_response_code(500);
    echo json_encode([
        'success' => false,
        'error' => 'No files were uploaded',
        'details' => $errors
    ]);
}
?>
