import cartesia
print("Items in cartesia:", dir(cartesia))
try:
    from cartesia import AsyncCartesia
    print("AsyncCartesia found")
except ImportError:
    print("AsyncCartesia NOT found")
