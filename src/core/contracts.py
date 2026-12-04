from flask import jsonify


def success_response(message, data=None, status_code=200):
    """
    Return a standardized successful API response.
    """

    response = {
        "success": True,
        "message": message,
        "data": data
    }

    return jsonify(response), status_code


def error_response(message, status_code=400, details=None):
    """
    Return a standardized error API response.
    """

    response = {
        "success": False,
        "message": message,
        "details": details
    }

    return jsonify(response), status_code
