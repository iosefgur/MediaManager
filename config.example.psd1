# Copy this file to config.local.psd1 (git ignores it) and adjust it.
# The tools/app scripts read it; a script parameter of the same name still wins.
@{
    # The photo library. Read-only while MM_LIBRARY_WRITABLE is false. A UNC path or a local folder.
    LibraryRoot = '\\nas\photos'

    # Where the app keeps everything it creates: database backups, previews, logs, models,
    # Python environments. Must be outside the repository.
    DataDir     = 'D:\MediaManagerData'

    # Optional, defaults shown.
    # OutputRoot = 'D:\MediaManagerData\private\local-output'   # derived and edited files
    # AppDataDir = 'D:\MediaManagerData\private\appdata-nas'    # previews, map file, logs
    # Container  = 'mm-db'                                       # Docker container of the database
    # DbPort     = 55440
    # DbName     = 'mm_family'
    # ApiPort    = 8775
    # FfmpegPath    = 'D:\MediaManagerData\tools\ffmpeg\bin\ffmpeg.exe'   # video poster frames
    # FfprobePath   = 'D:\MediaManagerData\tools\ffmpeg\bin\ffprobe.exe'  # video dates, length, place
    # VideoTimezone = 'Asia/Jerusalem'   # zone for video times stored as universal time; default: the server's zone
}
