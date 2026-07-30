from art import text2art


def generate_banner():
    artwork = text2art("Hacking for Good", "random")
    width = len(artwork.split("\n")[0])
    dynamic_line = "-" * width
    print("")
    print(dynamic_line)
    print(artwork)
    print(" " * (width // 2 - 15) + "Powered by Yack. Made with 🫶.")
    print(" " * (width // 2 - 15) + "------ https://yack.one ------" + "\n")
    print(dynamic_line + "\n")
