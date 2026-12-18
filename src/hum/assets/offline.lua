-- hum: play a saved copy instead of the stream. The daemon publishes user-data/hum/offline = {video id: file};
-- this runs just before mpv's YouTube hook (priority 10) and, when the video is saved, opens the file instead.
-- The playlist keeps the YouTube link, so the queue, the widget, chapters and skips stay the same.
mp.add_hook("on_load", 9, function()
    local path = mp.get_property("path", "")
    local vid = path:match("[?&]v=([%w_-]+)") or path:match("youtu%.be/([%w_-]+)")
    local saved = vid and (mp.get_property_native("user-data/hum/offline") or {})[vid]
    if saved and saved ~= "" and mp.get_property("stream-open-filename") == path then
        local f = io.open(saved, "rb")
        if f then
            f:close()
            mp.msg.info("playing the saved copy: " .. saved)
            mp.set_property("stream-open-filename", saved)
        end
    end
end)
