from studio import create_app

app = create_app()

if __name__ == "__main__":
    # Local-only by default. Do not change host to 0.0.0.0 unless you understand
    # the security implications and have added authentication.
    app.run(host="127.0.0.1", port=5000, debug=False)
