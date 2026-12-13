cask "agyfiles" do
  version "0.1.0"
  sha256 :no_check

  url "https://github.com/agyapps/agyfiles/releases/download/v#{version}/AgyFiles-#{version}-universal.dmg"
  name "AgyFiles"
  desc "Fast dual-pane file explorer with embedded PTY terminal, Quick Look, and virtual archive browsing"
  homepage "https://github.com/agyapps/agyfiles"

  depends_on macos: ">= :monterey"

  app "AgyFiles.app"
  binary "#{appdir}/AgyFiles.app/Contents/MacOS/agyfiles"

  zap trash: [
    "~/.config/agyfiles",
    "~/Library/Application Support/org.agyapps.agyfiles",
    "~/Library/Caches/org.agyapps.agyfiles",
  ]
end
