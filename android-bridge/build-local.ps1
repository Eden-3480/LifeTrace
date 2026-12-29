param([switch]$Watch, [string]$SigningDirectory, [string]$PreviousApk)
$ErrorActionPreference='Stop'
if ($SigningDirectory) { $SigningDirectory=(Resolve-Path -LiteralPath $SigningDirectory).Path }
if ($PreviousApk) { $PreviousApk=(Resolve-Path -LiteralPath $PreviousApk).Path }
Set-Location $PSScriptRoot
function Invoke-BuildTool([string]$ToolName,[string[]]$Parameters) {
    & $ToolName @Parameters
    if ($LASTEXITCODE -ne 0) {throw "$ToolName failed"}
}
$tools="$PSScriptRoot\build"
$pkg=if($Watch){"local.lifetrace.watch"}else{"local.lifetrace"}
$name=if($Watch){"LifeTrace-Watch"}else{"LifeTrace-Bridge"}
$project=if($Watch){"..\watch-recorder"}else{"."}
$min=if($Watch){26}else{34}
$target="$tools\$name"
New-Item -ItemType Directory -Path "$target\classes" -Force | Out-Null
if(!(Test-Path "$tools\aapt2.exe")){
    Push-Location $tools
    try {Invoke-BuildTool jar @("xf","aapt2.jar","aapt2.exe")} finally {Pop-Location}
}
$metadata = Get-Content -LiteralPath "$PSScriptRoot\..\release.properties" -Raw | ConvertFrom-StringData
if ($metadata.version -notmatch '^\d+\.\d+\.\d+$' -or $metadata.androidCode -notmatch '^[1-9]\d*$') { throw 'Invalid release version' }
$version='android:versionCode="{0}" android:versionName="{1}"' -f $metadata.androidCode,$metadata.version
$manifest=(Get-Content "$project\src\main\AndroidManifest.xml" -Raw -Encoding UTF8).Replace('<manifest ',('<manifest package="'+$pkg+'" '+$version+' '))
[IO.File]::WriteAllText("$target\AndroidManifest.xml",$manifest)
Invoke-BuildTool "$tools\aapt2.exe" @("link","-I","$tools\android.jar","--manifest","$target\AndroidManifest.xml","--min-sdk-version","$min","--target-sdk-version","34","-o","$target\unsigned.apk")
$src=(Get-ChildItem "$project\src\main\java" -Recurse -Filter "*.java").FullName
if($Watch){
    $src=@($src)+@("Transport","MediaUpload","SyncStore","AudioPanel","AudioQueue","DeviceCheck" | ForEach-Object {"src\main\java\local\lifetrace\$_.java"})
}
Invoke-BuildTool javac (@("-encoding","UTF-8","--release","17","-cp","$tools\android.jar","-d","$target\classes") + @($src))
Invoke-BuildTool jar @("cf","$target\classes.jar","-C","$target\classes",".")
Invoke-BuildTool java @("-cp","$tools\r8.jar","com.android.tools.r8.D8","--lib","$tools\android.jar","--min-api","$min","--output",$target,"$target\classes.jar")
Invoke-BuildTool jar @("uf","$target\unsigned.apk","-C",$target,"classes.dex")
Invoke-BuildTool javac @("-cp","$tools\apksig.jar","-d",$tools,"checks\PackageCheck.java")
$signing=if ($SigningDirectory) { $SigningDirectory } else { "$PSScriptRoot\.local-signing" }
New-Item -ItemType Directory -Force -Path $signing,"$PSScriptRoot\..\dist" | Out-Null
$ks="$signing\$name.p12"
$protected="$signing\$name.dpapi"
$previous=$env:LT_DEBUG_STOREPASS
try {
    if(Test-Path -LiteralPath $ks) {
        $secure=Get-Content -LiteralPath $protected -ErrorAction Stop | ConvertTo-SecureString
        $env:LT_DEBUG_STOREPASS=[Net.NetworkCredential]::new("",$secure).Password
    } else {
        if($SigningDirectory -or $PreviousApk -or (Test-Path -LiteralPath $protected)){throw "Missing signing key. Restore the original signing directory."}
        $env:LT_DEBUG_STOREPASS=[guid]::NewGuid().ToString("N")
        ConvertTo-SecureString $env:LT_DEBUG_STOREPASS -AsPlainText -Force | ConvertFrom-SecureString | Set-Content -Encoding Ascii -LiteralPath $protected
        Invoke-BuildTool keytool @("-genkeypair","-alias","lifetrace","-storetype","PKCS12","-keystore",$ks,"-storepass:env","LT_DEBUG_STOREPASS","-keyalg","RSA","-keysize","2048","-validity","3650","-dname","CN=LifeTrace Local Debug")
    }
    $arguments=@("-cp","$tools;$tools\apksig.jar","PackageCheck",$ks,"$target\unsigned.apk","$target\signed.apk")
    if ($PreviousApk) { $arguments+=$PreviousApk }
    Invoke-BuildTool java $arguments
    Copy-Item -LiteralPath "$target\signed.apk" -Destination "$PSScriptRoot\..\dist\$name-debug.apk" -Force
} finally {
    $env:LT_DEBUG_STOREPASS=$previous
}
